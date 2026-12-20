"""Explicit, job-scoped Instagram recovery using expiring public media."""

from __future__ import annotations

import hashlib
import hmac
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import requests

from .instagram_delivery import delivery_path
from .publication_config import shared_env
from .publication_media import _signing_key, delivery_1080_path


TMPFILES_LIMIT = 100_000_000


def _delivery_path(job) -> Path:
    path = Path(job.video_path)
    if (job.payload_json or {}).get("lower_quality_1080") is True:
        path = delivery_1080_path(path, reduced=True)
    return delivery_path(job, path) if path.is_file() and (job.payload_json or {}).get("instagram_copy") else path


def instagram_recovery_provider(job) -> str:
    # Measure the actual delivery file. A cached 1080p copy must not influence
    # the route when the operator is publishing the master.
    path = _delivery_path(job)
    if (path.is_file() and path.stat().st_size > TMPFILES_LIMIT) or (
        recovery_base_url() and (job.payload_json or {}).get("video_sha256")
    ):
        return "content_fabric"
    return "tmpfiles"


def recovery_base_url() -> str:
    base = shared_env("INSTAGRAM_RECOVERY_BASE_URL").rstrip("/")
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+", base):
        return ""
    return base


def original_recovery_available(job) -> bool:
    payload = job.payload_json or {}
    state = payload.get("instagram_upload") or {}
    path = Path(job.video_path)
    return bool(
        recovery_base_url() and payload.get("video_sha256")
        and path.suffix.lower() == ".mp4" and not path.is_symlink() and path.is_file()
        and 0 < path.stat().st_size <= 1_000_000_000
        and (state.get("stage") in {"upload_rejected", "awaiting_url_upload"}
             or state.get("status_code") in {"ERROR", "EXPIRED"})
    )


def instagram_recovery_available(job) -> bool:
    state = (job.payload_json or {}).get("instagram_upload") or {}
    return bool(
        job.platform == "instagram"
        and job.status in {"failed", "needs_manual_action"}
        and not job.external_post_id
        and not state.get("media_id")
        and not state.get("publish_ambiguous")
        and state.get("status_code") != "PUBLISHED"
        and (
            state.get("stage") in {"upload_rejected", "awaiting_url_upload"}
            or state.get("status_code") in {"ERROR", "EXPIRED"}
            or state.get("upload_transport") == "url_pull"
        )
    )


def _request_scope(job) -> dict:
    source = Path(job.video_path)
    stat = source.stat()
    return {
        "job_id": str(job.id),
        "project_id": str(job.project_id),
        "language": job.language,
        "video_path": str(source.resolve()),
        "source_size": stat.st_size,
        "source_mtime_ns": stat.st_mtime_ns,
        "caption_sha256": hashlib.sha256(str(job.description or "").encode()).hexdigest(),
        "trial": bool((job.payload_json or {}).get("instagram_trial")),
    }


def instagram_recovery_request(job, user_id, *, original: bool = False) -> dict:
    if original and not original_recovery_available(job):
        raise ValueError("Оригинал недоступен для этой попытки восстановления.")
    return {
        "provider": "content_fabric" if original else instagram_recovery_provider(job),
        "original": original or (job.payload_json or {}).get("lower_quality_1080") is not True,
        "request_id": uuid.uuid4().hex,
        "requested_by": str(user_id),
        "requested_at": datetime.now(timezone.utc).isoformat(),
        "scope": _request_scope(job),
    }


def instagram_recovery_requested(job) -> bool:
    recovery = (job.payload_json or {}).get("instagram_url_recovery")
    if not recovery:
        return False
    if recovery.get("provider") not in ("tmpfiles", "content_fabric") or recovery.get("scope") != _request_scope(job):
        raise ValueError("Instagram recovery content changed; reopen recovery in the admin.")
    return True


_TMPFILES_FILE = r"(?P<file>[A-Za-z0-9][A-Za-z0-9_.-]{0,199}\.mp4)"
_TMPFILES_ID = r"(?P<id>[A-Za-z0-9_-]{1,64})"


def _temporary_url_parts(url: str) -> tuple[str, str, str]:
    parsed = urlparse(url)
    if (parsed.scheme != "https" or parsed.netloc != "tmpfiles.org"
            or parsed.query or parsed.fragment):
        raise ValueError("Temporary hosting returned an unexpected media URL.")
    signed = re.fullmatch(
        rf"/dl/\d{{9,12}}\.[0-9A-Fa-f]{{16,64}}/{_TMPFILES_ID}/{_TMPFILES_FILE}",
        parsed.path,
    )
    if signed:
        return "download", signed.group("id"), signed.group("file")
    legacy = re.fullmatch(rf"/dl/{_TMPFILES_ID}/{_TMPFILES_FILE}", parsed.path)
    if legacy and legacy.group("id").isdigit():
        return "download", legacy.group("id"), legacy.group("file")
    share = re.fullmatch(rf"/{_TMPFILES_ID}/{_TMPFILES_FILE}", parsed.path)
    if share:
        return "share", share.group("id"), share.group("file")
    raise ValueError("Temporary hosting returned an unexpected media URL.")


class _TmpfilesDownloadParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        values = dict(attrs)
        classes = set(str(values.get("class") or "").split())
        href = str(values.get("href") or "")
        if "download" in classes and href:
            self.urls.append(href)


def _temporary_download_url(url: str) -> str:
    kind, file_id, filename = _temporary_url_parts(url)
    if kind == "download":
        return url
    # Older responses used a numeric identifier and a directly derivable /dl/
    # path. Keep saved checkpoints and the legacy provider response reusable.
    if file_id.isdigit():
        return f"https://tmpfiles.org/dl/{file_id}/{filename}"
    # The current tmpfiles response is a share page. Its signed direct link is
    # embedded in the page and cannot be derived from the public identifier.
    # Do not follow redirects or accept a link for a different uploaded file.
    try:
        response = requests.get(url, timeout=(20, 60), allow_redirects=False)
    except requests.RequestException:
        raise ValueError("Temporary media download link could not be resolved.") from None
    if response.status_code != 200:
        raise ValueError(f"Temporary media download link failed: HTTP {response.status_code}.")
    body = response.content
    if len(body) > 100_000:
        raise ValueError("Temporary media download page was unexpectedly large.")
    try:
        parser = _TmpfilesDownloadParser()
        parser.feed(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("Temporary media download page was invalid.") from None
    matches = []
    for candidate in parser.urls:
        try:
            candidate_kind, candidate_id, candidate_file = _temporary_url_parts(candidate)
        except ValueError:
            continue
        if (candidate_kind == "download" and candidate_id == file_id
                and candidate_file == filename):
            matches.append(candidate)
    if len(set(matches)) != 1:
        raise ValueError("Temporary media download page did not contain the expected file link.")
    return matches[0]


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def temporary_instagram_video(video_path: Path, saved_source: dict | None, checkpoint) -> str:
    """Upload only the selected MP4, verify its bytes, and checkpoint before Meta.

    No account credentials are sent to storage. A valid checkpoint is reused;
    expired links are replaced only while creating a new Meta container.
    """
    size = video_path.stat().st_size
    if not 0 < size <= TMPFILES_LIMIT:
        raise ValueError("tmpfiles.org принимает до 100 MB. Откройте «Восстановить Instagram» для отправки без сжатия.")
    digest = _file_digest(video_path)
    now = datetime.now(timezone.utc)
    source = dict(saved_source or {})
    try:
        url = _temporary_download_url(source["url"])
        reusable = (
            not source.get("invalid") and source.get("sha256") == digest
            and datetime.fromisoformat(source["expires_at"]) > now + timedelta(minutes=10)
        )
    except (KeyError, ValueError, TypeError, AttributeError):
        reusable = False
    if not reusable:
        try:
            with video_path.open("rb") as media:
                response = requests.post(
                    "https://tmpfiles.org/api/v1/upload",
                    files={"file": (f"{uuid.uuid4().hex}.mp4", media, "video/mp4")},
                    data={"expire": "3600"}, timeout=(20, 300), allow_redirects=False,
                )
            if response.status_code != 200:
                raise ValueError(f"Temporary media upload failed: HTTP {response.status_code}.")
            payload = response.json()
            if payload.get("status") != "success":
                raise ValueError("Temporary media upload was not accepted.")
            url = _temporary_download_url(payload["data"]["url"])
        except requests.RequestException:
            raise ValueError("Temporary media upload failed; retry recovery in the admin.") from None
        source = {
            "url": url, "sha256": digest, "size": size, "verified": False,
            # Leave room for request latency and the provider's deletion clock.
            "expires_at": (now + timedelta(minutes=55)).isoformat(),
        }
        checkpoint(source)
    if not source.get("verified"):
        def invalidate():
            source["invalid"] = True
            checkpoint(source)

        _verify_download(url, size, digest, invalidate)
        source["verified"] = True
        checkpoint(source)
    if datetime.fromisoformat(source["expires_at"]) <= datetime.now(timezone.utc) + timedelta(minutes=10):
        raise ValueError("Temporary media link is expiring; retry recovery in the admin.")
    return url


def _verify_download(url: str, size: int, digest: str, invalidate) -> None:
    downloaded = hashlib.sha256()
    received = 0
    deadline = time.monotonic() + min(2700, max(300, size / 150_000))
    try:
        with requests.get(url, stream=True, timeout=(20, 60), allow_redirects=False) as response:
            if response.status_code != 200:
                if response.status_code in {404, 410}:
                    invalidate()
                raise ValueError(f"Temporary media verification failed: HTTP {response.status_code}.")
            for chunk in response.iter_content(1024 * 1024):
                if time.monotonic() > deadline:
                    raise ValueError("Temporary media verification timed out; retry recovery in the admin.")
                received += len(chunk)
                if received > size:
                    invalidate()
                    raise ValueError("Temporary media does not match the selected video.")
                downloaded.update(chunk)
    except requests.RequestException:
        raise ValueError("Temporary media verification failed; retry recovery in the admin.") from None
    if received != size or downloaded.hexdigest() != digest:
        invalidate()
        raise ValueError("Temporary media does not match the selected video.")


def _recovery_token(job, path: Path, expires: int) -> str:
    stat = path.stat()
    request_id = job.payload_json["instagram_url_recovery"]["request_id"]
    message = (
        f"instagram:{job.id}:{request_id}:{job.attempt_count}:{expires}:"
        f"{stat.st_size}:{stat.st_mtime_ns}:{path.resolve()}"
    ).encode()
    return f"ig.{expires}." + hmac.new(_signing_key(), message, hashlib.sha256).hexdigest()


def instagram_recovery_file(job, token: str) -> Path | None:
    match = re.fullmatch(r"ig\.([0-9]{10})\.[a-f0-9]{64}", token)
    if not match or int(match[1]) <= time.time():
        return None
    if job.platform != "instagram" or job.status != "publishing" or job.external_post_id:
        return None
    recovery = (job.payload_json or {}).get("instagram_url_recovery") or {}
    if recovery.get("provider") != "content_fabric" or not instagram_recovery_requested(job):
        return None
    path = _delivery_path(job)
    if path.is_symlink() or not path.is_file():
        return None
    if not hmac.compare_digest(token, _recovery_token(job, path, int(match[1]))):
        return None
    return path


def signed_instagram_video(job, video_path: Path) -> str:
    base = recovery_base_url()
    if not base:
        raise ValueError("Для восстановления Instagram нужен HTTPS-адрес Content Fabric.")
    if video_path != _delivery_path(job) or video_path.is_symlink():
        raise ValueError("Instagram delivery file changed. Reopen recovery in the admin.")
    digest = _file_digest(video_path)
    if video_path == Path(job.video_path) and digest != job.payload_json.get("video_sha256"):
        raise ValueError("Оригинал отличается от утверждённого файла. Загрузка остановлена.")
    copy = job.payload_json.get("instagram_copy")
    if copy and video_path != Path(job.video_path) and video_path != delivery_1080_path(Path(job.video_path), reduced=True):
        if digest != copy["sha256"]:
            raise ValueError("Копия Instagram изменилась.")
    expires = int(time.time()) + 3600
    token = _recovery_token(job, video_path, expires)
    url = f"{base}/publication-media/{job.id}/{token}/video.mp4"
    # Check the public route, including the tunnel, before contacting Meta.
    _verify_download(url, video_path.stat().st_size, digest, lambda: None)
    if expires <= time.time() + 600:
        raise ValueError("Instagram media link is expiring. Retry recovery in the admin.")
    # Meta must use the exact URL whose bytes were verified. The private
    # edge cache is keyed by this signature and rechecks every request.
    if not hmac.compare_digest(token, _recovery_token(job, video_path, expires)):
        raise ValueError("Видео изменилось во время проверки.")
    return url
