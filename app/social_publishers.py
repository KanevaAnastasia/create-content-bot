"""Direct official-API publishing for queued social videos.

Secrets are strictly project-scoped.  For example, project
``grandma_kitchen`` reads only
``PUBLISH_GRANDMA_KITCHEN_YOUTUBE_REFRESH_TOKEN``. VK user OAuth can be
explicitly shared by projects with the same pinned user ID; community keys
and publication destinations always remain project-scoped.
"""

from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import os
import secrets
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterable
from urllib.parse import urlparse

import requests
from sqlalchemy import or_, select

from .db import SessionLocal
from .models import Project, PublicationJob
from .publication_config import project_env, project_env_name, shared_env
from .publication_media import PublicationDeliveryError, original_or_reduced_video, prepare_publication_master
from .publish_secret_store import set_project_secrets
from .vk_credentials import locked_vk_credentials
from . import instagram_delivery, instagram_retry, instagram_sponsor_notifications, zernio_publisher
from .publications import (
    PUBLICATION_STATUS_APPROVED,
    PUBLICATION_STATUS_FAILED,
    PUBLICATION_STATUS_NEEDS_MANUAL_ACTION,
    PUBLICATION_STATUS_PUBLISHED,
    PUBLICATION_STATUS_PUBLISHING,
    PUBLICATION_STATUS_SCHEDULED,
)


DEFAULT_REQUEST_TIMEOUT = (20, 300)
VK_VIDEO_UPLOAD_TIMEOUT = (300, 300)
YOUTUBE_UPLOAD_CHUNK_SIZE = 2 * 1024 * 1024
INSTAGRAM_TOKEN_REFRESH_WINDOW_SECONDS = 7 * 24 * 60 * 60
SUPPORTED_DIRECT_PLATFORMS = frozenset({"youtube", "instagram", "tiktok", "vk"})


class PublicationNeedsReview(PublicationDeliveryError):
    """A remote write may have succeeded; do not create another copy."""


@dataclass(frozen=True, slots=True)
class PlatformReadiness:
    platform: str
    language: str
    ready: bool
    missing: tuple[str, ...]
    note: str = ""


def _required_keys(platform: str, language: str) -> tuple[str, ...]:
    lang = str(language or "ru").strip().upper()
    return {
        "youtube": (
            f"YOUTUBE_CHANNEL_ID_{lang}",
        ),
        "instagram": (
            f"INSTAGRAM_BUSINESS_ACCOUNT_ID_{lang}",
        ),
        "tiktok": ("TIKTOK_OPEN_ID",),
        "vk": (f"VK_GROUP_ID_{lang}",),
    }.get(str(platform or "").strip().lower(), ())


def platform_readiness(project_slug: str, platform: str, language: str) -> PlatformReadiness:
    normalized_platform = str(platform or "").strip().lower()
    normalized_language = str(language or "").strip().lower()
    if normalized_platform == "tiktok":
        provider = project_env(project_slug, "TIKTOK_PROVIDER", "direct")
        if provider == "zernio":
            missing = tuple(project_env_name(project_slug, key) for key in zernio_publisher.CONFIG_KEYS
                            if not project_env(project_slug, key))
            return PlatformReadiness(normalized_platform, normalized_language, not missing, missing,
                                     "Zernio · TikTok (free-only)" if not missing else "")
        if provider != "direct":
            return PlatformReadiness(normalized_platform, normalized_language, False, (), "Unknown TikTok provider")
    required = _required_keys(normalized_platform, normalized_language)
    missing = [project_env_name(project_slug, key) for key in required if not project_env(project_slug, key)]
    if normalized_platform == "youtube":
        lang = normalized_language.upper()
        for key in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"):
            if not (
                project_env(project_slug, f"{key}_{lang}")
                or project_env(project_slug, key)
            ):
                missing.append(project_env_name(project_slug, f"{key}_{lang}"))
    if normalized_platform == "instagram":
        lang = normalized_language.upper()
        if not (
            project_env(project_slug, f"INSTAGRAM_ACCESS_TOKEN_{lang}")
            or project_env(project_slug, "INSTAGRAM_ACCESS_TOKEN")
        ):
            missing.append(project_env_name(project_slug, f"INSTAGRAM_ACCESS_TOKEN_{lang}"))
    if normalized_platform == "tiktok" and not project_env(project_slug, "TIKTOK_ACCESS_TOKEN"):
        for key in ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_REFRESH_TOKEN"):
            if not project_env(project_slug, key):
                missing.append(project_env_name(project_slug, key))
    if normalized_platform == "vk":
        wall_key = f"VK_COMMUNITY_TOKEN_{normalized_language.upper()}"
        if not project_env(project_slug, wall_key):
            missing.append(project_env_name(project_slug, wall_key))
        if not (
            project_env(project_slug, "VK_USER_ID")
            or project_env(project_slug, "VK_USER_SCREEN_NAME")
        ):
            missing.append(project_env_name(project_slug, "VK_USER_ID"))
        try:
            credentials_project = _vk_credentials_project(project_slug)
        except PublicationDeliveryError as exc:
            return PlatformReadiness(normalized_platform, normalized_language, False, (), str(exc))
        if not project_env(credentials_project, "VK_ACCESS_TOKEN"):
            oauth_keys = ("VK_CLIENT_ID", "VK_REFRESH_TOKEN", "VK_DEVICE_ID", "VK_REDIRECT_URI")
            missing.extend(
                project_env_name(credentials_project, key)
                for key in oauth_keys
                if not project_env(credentials_project, key)
            )
    supported = normalized_platform in SUPPORTED_DIRECT_PLATFORMS
    return PlatformReadiness(
        platform=normalized_platform,
        language=normalized_language,
        ready=supported and not missing,
        missing=tuple(missing),
        note=("VK · клип + стена; репост в сториз вручную" if normalized_platform == "vk" else "Official direct API")
        if supported and not missing else ("Unsupported platform" if not supported else ""),
    )


def _response_json(response: requests.Response, context: str) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception as exc:
        if context.startswith("Instagram") and instagram_retry.transient_response(response.status_code, {}):
            raise instagram_retry.TemporaryFailure(f"{context}: HTTP {response.status_code}") from exc
        raise PublicationDeliveryError(f"{context}: invalid JSON response ({response.status_code})") from exc
    if not response.ok:
        detail = (payload.get("error") or payload) if isinstance(payload, dict) else payload
        if context.startswith("Instagram") and instagram_retry.transient_response(response.status_code, detail):
            raise instagram_retry.TemporaryFailure(f"{context}: HTTP {response.status_code}, temporary error")
        raise PublicationDeliveryError(f"{context}: HTTP {response.status_code}: {detail}")
    return payload if isinstance(payload, dict) else {}


def _youtube_env(project_slug: str, key: str, language: str) -> str:
    lang = str(language or "ru").strip().upper()
    return project_env(project_slug, f"{key}_{lang}") or project_env(project_slug, key)


def _youtube_access_token(project_slug: str, language: str) -> str:
    response = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": _youtube_env(project_slug, "YOUTUBE_CLIENT_ID", language),
            "client_secret": _youtube_env(project_slug, "YOUTUBE_CLIENT_SECRET", language),
            "refresh_token": _youtube_env(project_slug, "YOUTUBE_REFRESH_TOKEN", language),
            "grant_type": "refresh_token",
        },
        timeout=DEFAULT_REQUEST_TIMEOUT,
    )
    if not response.ok:
        try:
            error = str((response.json() or {}).get("error") or "").strip()
        except (TypeError, ValueError):
            error = ""
        if error == "invalid_grant":
            raise PublicationDeliveryError(
                f"YouTube {str(language or 'ru').upper()} authorization expired or was revoked "
                f"(invalid_grant). Reconnect this exact channel before retrying the publication."
            )
    payload = _response_json(response, "YouTube OAuth refresh")
    token = str(payload.get("access_token") or "").strip()
    if not token:
        raise PublicationDeliveryError("YouTube OAuth refresh returned no access_token.")
    return token


def _set_youtube_thumbnail(access_token: str, video_id: str, cover_path: str | Path) -> str:
    """Apply a custom thumbnail after a YouTube video finishes processing."""
    path = Path(cover_path)
    if not path.is_file():
        return "cover_missing"
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        status_response = requests.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params={"part": "processingDetails", "id": video_id},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        status_payload = _response_json(status_response, "YouTube processing status")
        items = status_payload.get("items") if isinstance(status_payload.get("items"), list) else []
        details = items[0].get("processingDetails") if items and isinstance(items[0], dict) else {}
        status = str((details or {}).get("processingStatus") or "").lower()
        if status == "succeeded":
            break
        if status in {"failed", "terminated"}:
            return f"processing_{status}"
        time.sleep(5)
    else:
        return "processing_timeout"

    mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    with path.open("rb") as handle:
        response = requests.post(
            "https://www.googleapis.com/upload/youtube/v3/thumbnails/set",
            params={"videoId": video_id},
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": mime_type,
                "Content-Length": str(path.stat().st_size),
            },
            data=handle,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
    _response_json(response, "YouTube custom thumbnail")
    return "applied"


def _youtube_upload_fingerprint(job: PublicationJob, video_path: Path) -> str:
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    source_digest = str(payload.get("video_sha256") or "").strip()
    if not source_digest or payload.get("lower_quality_1080") is True:
        digest = hashlib.sha256()
        with video_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        source_digest = digest.hexdigest()
    material = json.dumps(
        {
            "video": source_digest,
            "title": str(job.title or "")[:100],
            "description": str(job.description or "")[:5000],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _publish_youtube(
    job: PublicationJob,
    project_slug: str,
    persist: Callable[[], None] | None = None,
) -> str:
    """Publish through a persisted resumable session.

    The session URL is saved before video bytes are sent. If a worker stops after
    YouTube accepted the bytes, the next retry asks that exact session for its
    committed offset/result instead of initializing a second video.
    """

    def save_state(state: dict[str, Any]) -> None:
        payload = job.payload_json if isinstance(job.payload_json, dict) else {}
        job.payload_json = {**payload, "youtube_upload": dict(state)}
        if persist is not None:
            persist()

    token = _youtube_access_token(project_slug, str(job.language or "ru"))
    headers = {"Authorization": f"Bearer {token}"}
    channel_response = requests.get(
        "https://www.googleapis.com/youtube/v3/channels",
        params={"part": "id", "mine": "true"},
        headers=headers,
        timeout=DEFAULT_REQUEST_TIMEOUT,
    )
    channel_payload = _response_json(channel_response, "YouTube channel check")
    actual_ids = {str(row.get("id") or "") for row in channel_payload.get("items", []) if isinstance(row, dict)}
    expected_id = project_env(project_slug, f"YOUTUBE_CHANNEL_ID_{job.language.upper()}")
    if expected_id not in actual_ids:
        raise PublicationDeliveryError(
            f"YouTube OAuth belongs to {sorted(actual_ids) or ['unknown channel']}, expected {expected_id}."
        )

    video_path = original_or_reduced_video(job)
    mime_type = mimetypes.guess_type(video_path.name)[0] or "video/mp4"
    privacy = shared_env("YOUTUBE_PRIVACY_STATUS", "public").lower()
    if privacy not in {"private", "unlisted", "public"}:
        privacy = "public"
    metadata = {
        "snippet": {
            "title": str(job.title or job.description or video_path.stem)[:100],
            "description": str(job.description or "")[:5000],
            "categoryId": shared_env("YOUTUBE_CATEGORY_ID", "22"),
        },
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    total_size = video_path.stat().st_size
    fingerprint = _youtube_upload_fingerprint(job, video_path)
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    state = dict(payload.get("youtube_upload") or {})
    if state and str(state.get("fingerprint") or "") != fingerprint:
        raise PublicationNeedsReview(
            "YouTube video or metadata changed after upload started; reconcile the saved session first."
        )
    video_id = str(state.get("video_id") or "").strip()
    upload_url = str(state.get("upload_url") or "").strip()
    offset = 0

    if upload_url and not video_id:
        status_response = requests.put(
            upload_url,
            headers={
                **headers,
                "Content-Length": "0",
                "Content-Range": f"bytes */{total_size}",
            },
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        if status_response.status_code in {200, 201}:
            status_payload = _response_json(status_response, "YouTube resumable upload status")
            video_id = str(status_payload.get("id") or "").strip()
        elif status_response.status_code == 308:
            committed = str(status_response.headers.get("Range") or "").strip()
            if committed.startswith("bytes=0-"):
                try:
                    offset = int(committed.split("-", 1)[1]) + 1
                except ValueError:
                    offset = 0
        elif status_response.status_code in {404, 410}:
            state = {}
            upload_url = ""
            save_state(state)
        else:
            _response_json(status_response, "YouTube resumable upload status")

    if not upload_url and not video_id:
        init_response = requests.post(
            "https://www.googleapis.com/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "false"},
            headers={
                **headers,
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(total_size),
                "X-Upload-Content-Type": mime_type,
            },
            json=metadata,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        if not init_response.ok:
            _response_json(init_response, "YouTube upload initialization")
        upload_url = str(init_response.headers.get("Location") or "").strip()
        if not upload_url:
            raise PublicationDeliveryError("YouTube did not return a resumable upload URL.")
        state = {
            "fingerprint": fingerprint,
            "upload_url": upload_url,
            "total_size": total_size,
            "stage": "initialized",
        }
        save_state(state)

    if not video_id:
        if offset >= total_size:
            raise PublicationNeedsReview(
                "YouTube accepted all bytes but returned no video id; retry will reconcile the saved session."
            )
        # Send bounded chunks rather than the whole remaining 150-300 MB file in
        # one request.  Parallel platform delivery can otherwise starve the socket
        # long enough to hit its write timeout.  Every 308 response records the
        # server-confirmed byte boundary, so a retry resumes the same session and
        # can never create a duplicate video.
        with video_path.open("rb") as handle:
            while offset < total_size and not video_id:
                handle.seek(offset)
                chunk_end = min(offset + YOUTUBE_UPLOAD_CHUNK_SIZE, total_size) - 1
                chunk = handle.read(chunk_end - offset + 1)
                if len(chunk) != chunk_end - offset + 1:
                    raise PublicationDeliveryError("YouTube video changed or became unreadable during upload.")
                state.update({"stage": "uploading", "offset": offset})
                save_state(state)
                upload_response = requests.put(
                    upload_url,
                    headers={
                        **headers,
                        "Content-Type": mime_type,
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{chunk_end}/{total_size}",
                    },
                    data=chunk,
                    timeout=DEFAULT_REQUEST_TIMEOUT,
                )
                if upload_response.status_code == 308:
                    committed = str(upload_response.headers.get("Range") or "").strip()
                    if not committed.startswith("bytes=0-"):
                        raise PublicationDeliveryError(
                            "YouTube did not confirm the uploaded chunk; retry will reconcile the saved session."
                        )
                    try:
                        next_offset = int(committed.split("-", 1)[1]) + 1
                    except ValueError as exc:
                        raise PublicationDeliveryError(
                            "YouTube returned an invalid resumable byte range."
                        ) from exc
                    if next_offset <= offset or next_offset > total_size:
                        raise PublicationDeliveryError(
                            "YouTube returned a non-progressing resumable byte range."
                        )
                    offset = next_offset
                    state.update({"stage": "uploading", "offset": offset})
                    save_state(state)
                    continue
                upload_payload = _response_json(upload_response, "YouTube video upload")
                video_id = str(upload_payload.get("id") or "").strip()
    if not video_id:
        raise PublicationDeliveryError("YouTube upload completed without a video id.")
    state.update({"fingerprint": fingerprint, "video_id": video_id, "stage": "uploaded"})
    save_state(state)
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    cover_path = str(payload.get("cover_path") or "").strip()
    if cover_path:
        try:
            cover_status = _set_youtube_thumbnail(token, video_id, cover_path)
        except Exception as exc:
            cover_status = f"failed:{type(exc).__name__}"
        job.payload_json = {**payload, "cover_delivery": cover_status}
        if persist is not None:
            persist()
    return video_id


def _refresh_instagram_access_token(
    project_slug: str,
    language: str,
    access_token: str,
    *,
    language_scoped: bool,
) -> str:
    lang = str(language or "ru").strip().upper()
    app_id = (
        project_env(project_slug, f"INSTAGRAM_APP_ID_{lang}")
        or project_env(project_slug, "INSTAGRAM_APP_ID")
    )
    app_secret = (
        project_env(project_slug, f"INSTAGRAM_APP_SECRET_{lang}")
        or project_env(project_slug, "INSTAGRAM_APP_SECRET")
    )
    if not app_id or not app_secret:
        raise PublicationDeliveryError(
            f"Instagram {lang} token is near expiry, but its app id or app secret is not configured."
        )
    version = shared_env("META_GRAPH_API_VERSION", "v27.0")
    try:
        response = requests.get(
            f"https://graph.facebook.com/{version}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": app_id,
                "client_secret": app_secret,
                "fb_exchange_token": access_token,
            },
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise PublicationDeliveryError(
            f"Instagram {lang} token refresh request failed ({type(exc).__name__})."
        ) from exc
    try:
        payload = response.json()
    except Exception as exc:
        raise PublicationDeliveryError(
            f"Instagram {lang} token refresh returned invalid JSON ({response.status_code})."
        ) from exc
    refreshed_token = str(payload.get("access_token") or "").strip() if isinstance(payload, dict) else ""
    if not response.ok or not refreshed_token:
        error = payload.get("error") if isinstance(payload, dict) else None
        error_code = error.get("code") if isinstance(error, dict) else None
        raise PublicationDeliveryError(
            f"Instagram {lang} token refresh failed with HTTP {response.status_code}"
            f"{f' (code {error_code})' if error_code else ''}."
        )

    suffix = f"_{lang}" if language_scoped else ""
    values = {f"INSTAGRAM_ACCESS_TOKEN{suffix}": refreshed_token}
    expires_in = payload.get("expires_in")
    try:
        expires_in_seconds = int(expires_in) if expires_in is not None else 0
    except (TypeError, ValueError):
        expires_in_seconds = 0
    if expires_in_seconds > 0:
        values[f"INSTAGRAM_ACCESS_TOKEN_EXPIRES_AT{suffix}"] = str(
            int(time.time()) + expires_in_seconds
        )
    set_project_secrets(project_slug, values)
    return refreshed_token


def _instagram_access_token(project_slug: str, language: str) -> str:
    lang = str(language or "ru").strip().upper()
    scoped_token = project_env(project_slug, f"INSTAGRAM_ACCESS_TOKEN_{lang}")
    language_scoped = bool(scoped_token)
    access_token = scoped_token or project_env(project_slug, "INSTAGRAM_ACCESS_TOKEN")
    if not access_token:
        return ""
    expiry_key = (
        f"INSTAGRAM_ACCESS_TOKEN_EXPIRES_AT_{lang}"
        if language_scoped
        else "INSTAGRAM_ACCESS_TOKEN_EXPIRES_AT"
    )
    expires_at_raw = project_env(project_slug, expiry_key)
    if not expires_at_raw:
        return access_token
    try:
        expires_at = int(expires_at_raw)
    except ValueError:
        return access_token
    # Meta debug_token uses an explicit zero for no fixed token expiry. This is
    # distinct from revoked permissions or the separate data-access expiry.
    if expires_at == 0 or expires_at > int(time.time()) + INSTAGRAM_TOKEN_REFRESH_WINDOW_SECONDS:
        return access_token
    return _refresh_instagram_access_token(
        project_slug,
        lang,
        access_token,
        language_scoped=language_scoped,
    )


def refresh_expiring_instagram_tokens(
    project_slugs: Iterable[str] | None = None,
) -> list[dict[str, str]]:
    """Refresh configured language-scoped Meta tokens before they expire."""
    if project_slugs is None:
        with SessionLocal() as db:
            project_slugs = tuple(
                db.scalars(select(Project.slug).where(Project.is_active.is_(True))).all()
            )
    results: list[dict[str, str]] = []
    for project_slug in project_slugs:
        normalized_slug = str(project_slug or "").strip()
        if not normalized_slug:
            continue
        for language in ("ru", "en"):
            lang = language.upper()
            token = project_env(normalized_slug, f"INSTAGRAM_ACCESS_TOKEN_{lang}")
            expires_at = project_env(
                normalized_slug,
                f"INSTAGRAM_ACCESS_TOKEN_EXPIRES_AT_{lang}",
            )
            if not token or not expires_at:
                continue
            try:
                refreshed = _instagram_access_token(normalized_slug, language)
            except Exception as exc:
                results.append(
                    {
                        "project": normalized_slug,
                        "language": language,
                        "status": "error",
                        "detail": type(exc).__name__,
                    }
                )
            else:
                results.append(
                    {
                        "project": normalized_slug,
                        "language": language,
                        "status": "refreshed" if refreshed != token else "valid",
                    }
                )
    return results


def _verify_instagram_publish_identity(base_url: str, access_token: str, account_id: str) -> dict[str, str]:
    """Reading an IG account does not prove that a Page token can publish to it."""

    def get(path: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            response = requests.get(
                f"{base_url}/{path}", params=params,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=DEFAULT_REQUEST_TIMEOUT,
            )
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            # requests exceptions can contain input_token in the debug URL.
            raise PublicationDeliveryError(f"Instagram identity check failed ({type(exc).__name__}).") from exc
        if not response.ok or not isinstance(payload, dict):
            error = payload.get("error", {}) if isinstance(payload, dict) else {}
            code = error.get("code") if isinstance(error, dict) else None
            if instagram_retry.transient_response(response.status_code, error):
                raise instagram_retry.TemporaryFailure(f"Instagram identity check: HTTP {response.status_code}")
            raise PublicationNeedsReview(f"Instagram identity check denied (HTTP {response.status_code}, code {code}); reconnect this account.")
        return payload

    debug = get("debug_token", {"input_token": access_token}).get("data") or {}
    if debug.get("is_valid") is not True or "instagram_content_publish" not in (debug.get("scopes") or []):
        raise PublicationNeedsReview("Instagram token is invalid or lacks instagram_content_publish; reconnect this account.")
    token_type = str(debug.get("type") or "").upper()
    if token_type == "PAGE":
        page = get("me", {"fields": "id,name,instagram_business_account"})
        linked_id = str((page.get("instagram_business_account") or {}).get("id") or "")
        if linked_id != account_id:
            raise PublicationNeedsReview(
                f"Instagram Page token belongs to '{page.get('name') or page.get('id')}' "
                f"(linked Instagram {linked_id or 'none'}), not configured account {account_id}. "
                "Connect the correct Page token or an authorized user token for this project/language."
            )
    for grant in (debug.get("granular_scopes") or []) if token_type != "PAGE" else []:
        if grant.get("scope") == "instagram_content_publish" and "target_ids" in grant:
            targets = {str(value) for value in grant.get("target_ids") or []}
            authorized = account_id in targets
            # Facebook Login grants can list Page IDs, while Business Login can
            # list IG IDs. Resolve the linked IG account before rejecting a grant.
            if not authorized:
                for target in targets:
                    try:
                        page = get(target, {"fields": "id,instagram_business_account"})
                    except PublicationNeedsReview:
                        continue
                    if str((page.get("instagram_business_account") or {}).get("id") or "") == account_id:
                        authorized = True
                        break
            if not authorized:
                raise PublicationNeedsReview("Instagram publishing permission does not include the configured account; reconnect this account.")
    account = get(account_id, {"fields": "id,username"})
    if str(account.get("id") or "") != account_id:
        raise PublicationNeedsReview("Instagram returned an unexpected account; reconnect before publishing.")
    return {"account_id": account_id, "username": str(account.get("username") or ""), "token_type": token_type}


def _publish_instagram(
    job: PublicationJob, project_slug: str, persist: Callable[[], None] | None = None
) -> str:
    version = shared_env("META_GRAPH_API_VERSION", "v27.0")
    account_id = project_env(project_slug, f"INSTAGRAM_BUSINESS_ACCOUNT_ID_{job.language.upper()}")
    access_token = _instagram_access_token(project_slug, job.language)
    base_url = f"https://graph.facebook.com/{version}"
    state = dict((job.payload_json or {}).get("instagram_upload") or {})
    url_fallback = project_env(project_slug, f"INSTAGRAM_URL_FALLBACK_{job.language.upper()}", "").lower()
    from .instagram_recovery import (
        instagram_recovery_request, instagram_recovery_requested, recovery_base_url,
        signed_instagram_video, temporary_instagram_video,
    )

    def save(**values: Any) -> None:
        state.update(values)
        job.payload_json = {**(job.payload_json or {}), "instagram_upload": dict(state)}
        if persist:
            persist()

    def container_status() -> str:
        response = requests.get(
            f"{base_url}/{state['creation_id']}",
            params={"fields": "status_code,status"},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        payload = _response_json(response, "Instagram container status")
        status = str(payload.get("status_code") or "").upper()
        save(status_code=status, status_detail=str(payload.get("status") or "")[:1000])
        return status

    if state and state.get("account_id") != account_id:
        raise PublicationNeedsReview("Instagram account changed after upload; reconcile the saved container first.")
    if state.get("media_id"):
        return str(state["media_id"])
    if job.external_post_id or (state.get("publish_ambiguous") and not state.get("creation_id")):
        raise PublicationNeedsReview("Instagram publish may have succeeded. Check the account before retrying.")
    try:
        admin_recovery = instagram_recovery_requested(job)
    except (OSError, ValueError) as exc:
        raise PublicationNeedsReview(str(exc)) from exc
    if admin_recovery:
        url_fallback = job.payload_json["instagram_url_recovery"]["provider"]
    automatic_signed = bool(
        not admin_recovery and url_fallback in {"", "content_fabric"} and recovery_base_url()
        and (job.payload_json or {}).get("video_sha256") and shared_env("PUBLICATION_MEDIA_SIGNING_KEY")
    )
    url_fallback_enabled = admin_recovery or automatic_signed or url_fallback in {"zernio", "public_media"}
    identity = _verify_instagram_publish_identity(base_url, access_token, account_id)
    save(**identity)
    video_path = Path(job.video_path)
    if not video_path.is_file():
        raise PublicationDeliveryError(f"Instagram video does not exist: {video_path}")
    original = (job.payload_json or {}).get("lower_quality_1080") is not True
    if len(str(job.description or "")) > 2200:
        raise PublicationDeliveryError("Instagram caption exceeds 2200 characters; shorten it before publishing.")

    selected = original_or_reduced_video(job)
    video_path = instagram_delivery.prepare_delivery(job, selected)
    file_size = video_path.stat().st_size
    if video_path != selected and persist:
        persist()

    # Facebook Login for Business supports Meta's resumable upload flow.  It lets
    # us send the local MP4 directly instead of exposing the admin or media through
    # a public HTTPS URL.
    create_data = {
        "media_type": "REELS",
        "upload_type": "resumable",
        "caption": str(job.description or ""),
        "access_token": access_token,
    }
    is_trial_reel = (
        str(job.language or "").strip().lower() == "ru"
        and bool((job.payload_json or {}).get("instagram_trial"))
    )
    if is_trial_reel:
        create_data["trial_params"] = json.dumps(
            {"graduation_strategy": "MANUAL"},
            separators=(",", ":"),
        )
    else:
        create_data["share_to_feed"] = "true"
    def media_fingerprint(path: Path) -> str:
        return hashlib.sha256(json.dumps({
            "path": str(path.resolve()), "size": path.stat().st_size,
            "mtime": path.stat().st_mtime_ns,
            "caption": create_data["caption"], "trial": is_trial_reel,
        }, sort_keys=True).encode()).hexdigest()

    fingerprint = media_fingerprint(video_path)
    saved_fingerprint = state.get("fingerprint")
    matches_container = saved_fingerprint == fingerprint
    if state.get("creation_id") and not matches_container:
        # Reconcile a previously submitted container even after a profile change.
        # Only the current profile may supply bytes for a new upload.
        source = Path(job.video_path)
        if state.get("delivery_source") == "approved_original" and media_fingerprint(source) == saved_fingerprint:
            matches_container = True
        for profile in ("instagram.v2", "instagram.v3", "normal1080", "reduced1080"):
            previous = source.with_name(f"{source.stem}.{profile}.mp4")
            if (previous.is_file() and previous.stat().st_mtime_ns >= source.stat().st_mtime_ns
                    and media_fingerprint(previous) == saved_fingerprint):
                matches_container = True
                break
    status = ""
    if state.get("creation_id"):
        status = container_status()
        if status == "PUBLISHED" or state.get("publish_ambiguous"):
            raise PublicationNeedsReview("Instagram publish may have succeeded. Check the account before retrying; the saved container was preserved.")
        upload_rejected = state.get("stage") == "upload_rejected" and status == "IN_PROGRESS"
        if ((original or state.get("delivery_source") == "approved_original")
                and saved_fingerprint != fingerprint
                and status not in {"ERROR", "EXPIRED"} and not upload_rejected):
            raise PublicationNeedsReview("В Instagram уже загружена другая версия. Проверьте её перед повтором.")
        # A definitive rupload rejection is the one safe exception to the
        # fingerprint guard.  For example, we may deliberately regenerate the
        # MP4 with a stricter encoder profile before the operator presses the
        # per-platform retry button.  Meta accepted neither bytes nor a publish
        # request in this state, so archive that dead container and start one
        # new direct upload.  Any other change remains blocked: it could create
        # a duplicate Reel for an upload Meta may still process.
        if not matches_container and not upload_rejected:
            raise PublicationNeedsReview("Instagram video or caption changed after upload; reconcile the saved container first.")
        # A broken direct upload can leave an empty container IN_PROGRESS.
        # Only abandon it after a full poll window and a fresh status check.
        # An acknowledged transfer (processing) may still finish normally.
        interrupted = (
            status == "IN_PROGRESS" and state.get("stage") == "upload_timed_out"
            and state.get("publish_ambiguous") is False and not state.get("upload_transport")
            and saved_fingerprint == fingerprint
        )
        if status in {"ERROR", "EXPIRED"} or upload_rejected or interrupted:
            previous = list(state.get("previous_containers") or [])
            prior = {"creation_id": state["creation_id"], "status_code": status,
                     "status_detail": state.get("status_detail", "")}
            if interrupted:
                prior["stage"] = state["stage"]
            if state.get("upload_error"):
                prior.update({key: state[key] for key in
                              ("upload_error", "upload_http_status", "upload_request_id") if key in state})
            previous.append(prior)
            use_url = state.get("upload_transport") == "url_pull" or (
                url_fallback_enabled and (state.get("stage") == "upload_rejected" or interrupted)
            ) or admin_recovery
            state = {"account_id": account_id, "previous_containers": previous[-5:]}
            if use_url:
                save(upload_transport="url_pull", stage="awaiting_url_upload")

    if not state.get("creation_id"):
        use_url = state.get("upload_transport") == "url_pull" or admin_recovery
        if use_url:
            if not url_fallback_enabled:
                raise PublicationNeedsReview("Instagram URL fallback is disabled for this project; enable it before retrying.")
            if url_fallback == "public_media" and not (
                project_env(project_slug, "INSTAGRAM_MEDIA_BASE_URL", "")
                or project_env(project_slug, "INSTAGRAM_MEDIA_URLS_FILE", "")
            ):
                raise PublicationNeedsReview("Instagram public media source is not configured for this project.")
            create_data.pop("upload_type", None)
            if automatic_signed:
                # The saved state is already reconciled. Use only our expiring,
                # job-specific URL. Never auto-consent to third-party hosting.
                recovery = instagram_recovery_request(job, "automatic")
                if recovery["provider"] != "content_fabric":
                    raise PublicationNeedsReview("Instagram automatic recovery requires Content Fabric.")
                job.payload_json = {**job.payload_json, "instagram_url_recovery": recovery}
                if persist:
                    persist()
            if automatic_signed or (admin_recovery and url_fallback == "content_fabric"):
                create_data["video_url"] = signed_instagram_video(job, video_path)
            elif admin_recovery:
                def save_source(source):
                    job.payload_json = {**(job.payload_json or {}), "instagram_temporary_source": source}
                    if persist:
                        persist()

                create_data["video_url"] = temporary_instagram_video(
                    video_path, (job.payload_json or {}).get("instagram_temporary_source"), save_source,
                )
            else:
                create_data["video_url"] = _instagram_hosted_video(video_path, project_slug)
        create_response = requests.post(
            f"{base_url}/{account_id}/media",
            data=create_data,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        create_payload = _response_json(create_response, "Instagram reel container")
        creation_id = str(create_payload.get("id") or "")
        upload_url = str(create_payload.get("uri") or "")
        if not creation_id or (not use_url and not upload_url):
            raise PublicationDeliveryError("Instagram did not return a creation id and upload URI.")
        if not use_url:
            parsed_upload_url = urlparse(upload_url)
            if (parsed_upload_url.scheme != "https" or parsed_upload_url.hostname != "rupload.facebook.com"
                    or parsed_upload_url.username or parsed_upload_url.password):
                raise PublicationDeliveryError("Instagram returned an unsafe resumable upload URI.")
        # Do not persist the upload URL (it can contain credentials). A crash before
        # upload is reconciled through the saved container, not a blind new upload.
        if video_path != selected:
            state.update(delivery_source="instagram_copy",
                         source_sha256=job.payload_json["instagram_copy"]["sha256"])
        elif original:
            state.update(delivery_source="approved_original",
                         source_sha256=(job.payload_json or {}).get("video_sha256"))
        else:
            state.update(delivery_source="reduced1080")
        if use_url:
            state["upload_transport"] = "url_pull"
        save(creation_id=creation_id, account_id=account_id, fingerprint=fingerprint,
             stage="processing" if use_url else "upload_started", publish_ambiguous=False)

        if not use_url:
            mime_type = mimetypes.guess_type(video_path.name)[0] or "video/mp4"
            try:
                with video_path.open("rb") as handle:
                    upload_response = requests.post(
                        upload_url,
                        headers={
                            "Authorization": f"OAuth {access_token}",
                            "offset": "0",
                            "file_size": str(file_size),
                            "Content-Type": mime_type,
                        },
                        data=handle,
                        timeout=DEFAULT_REQUEST_TIMEOUT,
                    )
                if not upload_response.ok:
                    try:
                        rejected_payload = upload_response.json()
                    except ValueError:
                        rejected_payload = {}
                    debug = rejected_payload.get("debug_info") if isinstance(rejected_payload, dict) else None
                    if (isinstance(debug, dict) and debug.get("retriable") is False
                            and debug.get("type") == "ProcessingFailedError"):
                        request_id = str(upload_response.headers.get("x-fb-request-id") or "")
                        # Keep diagnostics, not opaque provider payloads or credentials.
                        if not all(c.isalnum() or c in "_-:" for c in request_id):
                            request_id = ""
                        save(stage="upload_rejected", upload_error="ProcessingFailedError",
                             upload_http_status=upload_response.status_code,
                             upload_request_id=request_id[:200])
                _response_json(upload_response, "Instagram resumable video upload")
                save(stage="processing")
            except (requests.RequestException, PublicationDeliveryError):
                # Even an upload error may have accepted the bytes. Inspect the same
                # container rather than immediately creating another one.
                status = container_status()
                if status != "FINISHED":
                    if (url_fallback_enabled and state.get("stage") == "upload_rejected"
                            and status in {"IN_PROGRESS", "ERROR", "EXPIRED"}
                            and not state.get("publish_ambiguous")):
                        return _publish_instagram(job, project_slug, persist)
                    raise

    # A slow pull still needs the live per-attempt URL. Do not invalidate it
    # at the old ten-minute mark while Meta is fetching the file.
    signed_pull = (state.get("upload_transport") == "url_pull" and
                   (job.payload_json.get("instagram_url_recovery") or {}).get("provider") == "content_fabric")
    deadline = time.monotonic() + (2700 if signed_pull else 600)
    while time.monotonic() < deadline:
        status = container_status()
        if status == "FINISHED":
            break
        if status == "PUBLISHED":
            raise PublicationNeedsReview("Instagram container is already published; reconcile its media ID before retrying.")
        if status == "EXPIRED":
            raise instagram_retry.TemporaryFailure("Instagram container expired.")
        if status == "ERROR":
            raise PublicationDeliveryError(f"Instagram container failed: {state.get('status_detail') or status}.")
        time.sleep(15 if signed_pull else 5)
    else:
        if (state.get("stage") == "upload_started" and state.get("status_code") == "IN_PROGRESS"
                and state.get("publish_ambiguous") is False and not state.get("upload_transport")):
            save(stage="upload_timed_out")
        raise PublicationDeliveryError("Instagram reel processing timed out.")
    for attempt in range(3):
        # Persist BEFORE sending: a lost response must never cause a new Reel.
        save(stage="publishing", publish_ambiguous=True)
        try:
            publish_response = requests.post(
                f"{base_url}/{account_id}/media_publish",
                data={"creation_id": state["creation_id"], "access_token": access_token},
                timeout=DEFAULT_REQUEST_TIMEOUT,
            )
            publish_payload = publish_response.json()
        except (requests.RequestException, ValueError) as exc:
            raise PublicationNeedsReview("Instagram publish response was lost; check the saved container before retrying.") from exc
        if publish_response.ok and isinstance(publish_payload, dict) and publish_payload.get("id"):
            media_id = str(publish_payload["id"])
            save(media_id=media_id, stage="published", publish_ambiguous=False)
            break
        error = publish_payload.get("error", {}) if isinstance(publish_payload, dict) else {}
        if not isinstance(error, dict) or not error.get("code"):
            raise PublicationNeedsReview("Instagram publish returned no media ID; reconcile the saved container before retrying.")
        # Meta sometimes rejects a just-processed Reel with 2207085. Retry only
        # this explicit rejection, only on the SAME ready container, with a bound.
        save(stage="publish_rejected", publish_ambiguous=False,
             error_code=error.get("code"), error_subcode=error.get("error_subcode"))
        if error.get("error_subcode") == 2207085 and attempt < 2:
            time.sleep(10 * (attempt + 1))
            if container_status() == "FINISHED":
                continue
            raise PublicationNeedsReview("Instagram publish was rejected and its container is no longer ready; inspect before retrying.")
        _response_json(publish_response, "Instagram reel publish")
        raise PublicationDeliveryError("Instagram publish rejected the saved container.")
    # A permalink makes the admin monitor useful after delivery.  Do not turn a
    # successful publish into a failure if Meta delays or withholds the field.
    try:
        permalink = _instagram_media_permalink(media_id, access_token)
        if permalink.startswith("https://"):
            job.payload_json = {**(job.payload_json or {}), "external_post_url": permalink}
            if persist:
                persist()
    except Exception:
        pass
    return media_id


def _instagram_media_permalink(media_id: str, access_token: str) -> str:
    version = shared_env("META_GRAPH_API_VERSION", "v27.0")
    response = requests.get(
        f"https://graph.facebook.com/{version}/{media_id}",
        params={"fields": "permalink"},
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=(5, 10),
    )
    payload = _response_json(response, "Instagram media permalink")
    return str(payload.get("permalink") or "").strip()


def _instagram_hosted_video(video_path: Path, project_slug: str) -> str:
    """Use project-approved storage only after a definitive direct-upload rejection."""
    manifest = project_env(project_slug, "INSTAGRAM_MEDIA_URLS_FILE", "")
    if manifest:
        digest = hashlib.sha256(video_path.read_bytes()).hexdigest()
        try:
            sources = json.loads(Path(manifest).read_text(encoding="utf-8"))
            source = sources[digest]
            expires = datetime.fromisoformat(source["expires_at"])
            url = source["url"]
            parsed = urlparse(url)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.fragment or expires <= datetime.now(timezone.utc) + timedelta(minutes=10)):
                raise ValueError("Invalid or expired source")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise PublicationNeedsReview("Instagram media source is missing, invalid, or expires in less than ten minutes; refresh it for this exact file.") from None
        return url
    media_base = project_env(project_slug, "INSTAGRAM_MEDIA_BASE_URL", "").rstrip("/")
    if media_base:
        parsed = urlparse(media_base)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment):
            raise PublicationNeedsReview("Instagram media base must be an HTTPS URL without credentials, query, or fragment.")
        # The dedicated media server exposes only explicitly selected files by
        # content hash. A changed video cannot silently reuse an old URL.
        digest = hashlib.sha256(video_path.read_bytes()).hexdigest()
        return f"{media_base}/{digest}.mp4"
    return zernio_publisher.ZernioClient(project_slug).upload(video_path)


def _tiktok_access_token(project_slug: str) -> str:
    client_key = project_env(project_slug, "TIKTOK_CLIENT_KEY")
    client_secret = project_env(project_slug, "TIKTOK_CLIENT_SECRET")
    refresh_token = project_env(project_slug, "TIKTOK_REFRESH_TOKEN")
    if not all((client_key, client_secret, refresh_token)):
        token = project_env(project_slug, "TIKTOK_ACCESS_TOKEN")
        if not token:
            raise PublicationDeliveryError("TikTok OAuth credentials are not configured.")
        return token
    response = requests.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        data={
            "client_key": client_key,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        timeout=DEFAULT_REQUEST_TIMEOUT,
    )
    payload = _response_json(response, "TikTok OAuth refresh")
    if payload.get("error"):
        raise PublicationDeliveryError(
            f"TikTok OAuth refresh: {payload.get('error_description') or payload.get('error')}"
        )
    access_token = str(payload.get("access_token") or "").strip()
    rotated_refresh_token = str(payload.get("refresh_token") or "").strip()
    open_id = str(payload.get("open_id") or "").strip()
    expected_open_id = project_env(project_slug, "TIKTOK_OPEN_ID")
    if expected_open_id and open_id and open_id != expected_open_id:
        raise PublicationDeliveryError(
            f"TikTok token belongs to {open_id}, expected {expected_open_id}."
        )
    if not access_token or not rotated_refresh_token:
        raise PublicationDeliveryError("TikTok OAuth refresh returned incomplete credentials.")
    values = {
        "TIKTOK_ACCESS_TOKEN": access_token,
        "TIKTOK_REFRESH_TOKEN": rotated_refresh_token,
    }
    if open_id:
        values["TIKTOK_OPEN_ID"] = open_id
    set_project_secrets(project_slug, values)
    return access_token


def _tiktok_chunk_plan(total_size: int) -> tuple[int, int]:
    if total_size <= 0:
        raise PublicationDeliveryError("TikTok cannot upload an empty video file.")
    chunk_size = total_size if total_size <= 64 * 1024 * 1024 else 64 * 1024 * 1024
    return chunk_size, max(1, total_size // chunk_size)


def tiktok_creator_info(project_slug: str, *, access_token: str | None = None) -> dict[str, Any]:
    """Return the current creator posting capabilities for the connected account."""
    if project_env(project_slug, "TIKTOK_PROVIDER", "direct") == "zernio" and access_token is None:
        return zernio_publisher.creator_info(project_slug)
    access_token = access_token or _tiktok_access_token(project_slug)
    response = requests.post(
        "https://open.tiktokapis.com/v2/post/publish/creator_info/query/",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        json={},
        timeout=DEFAULT_REQUEST_TIMEOUT,
    )
    payload = _response_json(response, "TikTok creator info")
    error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    if error.get("code") not in {None, "", "ok"}:
        raise PublicationDeliveryError(f"TikTok creator info: {error}")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    return {
        "creator_nickname": str(data.get("creator_nickname") or ""),
        "creator_username": str(data.get("creator_username") or ""),
        "creator_avatar_url": str(data.get("creator_avatar_url") or ""),
        "privacy_level_options": [
            str(value)
            for value in data.get("privacy_level_options", [])
            if str(value or "").strip()
        ],
        "comment_disabled": bool(data.get("comment_disabled")),
        "duet_disabled": bool(data.get("duet_disabled")),
        "stitch_disabled": bool(data.get("stitch_disabled")),
        "max_video_post_duration_sec": int(data.get("max_video_post_duration_sec") or 0),
    }


def _publish_tiktok(job: PublicationJob, project_slug: str) -> str:
    access_token = _tiktok_access_token(project_slug)
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json; charset=UTF-8"}
    creator_data = tiktok_creator_info(project_slug, access_token=access_token)
    allowed_privacy = creator_data["privacy_level_options"]
    job_options = job.payload_json if isinstance(job.payload_json, dict) else {}
    requested_privacy = str(
        job_options.get("tiktok_privacy_level")
        or shared_env("TIKTOK_PRIVACY_LEVEL", "SELF_ONLY")
    )
    if requested_privacy not in allowed_privacy:
        raise PublicationDeliveryError(
            "TikTok privacy level is unavailable for this creator. Refresh the creator settings and choose again."
        )
    music_confirmed = job_options.get("tiktok_music_usage_confirmed")
    if music_confirmed is False:
        raise PublicationDeliveryError("TikTok music usage must be confirmed before publishing.")
    video_path = original_or_reduced_video(job)
    total_size = video_path.stat().st_size
    chunk_size, chunk_count = _tiktok_chunk_plan(total_size)
    # TikTok deliberately defines the count as floor(video_size/chunk_size).
    # Any trailing bytes are appended to the final chunk (which may be up to
    # 128 MB), rather than reported as an extra undersized chunk.
    init_response = requests.post(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        headers=headers,
        json={
            "post_info": {
                "title": str(job.description or job.title or "")[:2200],
                "privacy_level": requested_privacy,
                "disable_duet": bool(creator_data["duet_disabled"]) or not bool(
                    job_options.get("tiktok_allow_duet", False)
                ),
                "disable_comment": bool(creator_data["comment_disabled"]) or not bool(
                    job_options.get("tiktok_allow_comment", False)
                ),
                "disable_stitch": bool(creator_data["stitch_disabled"]) or not bool(
                    job_options.get("tiktok_allow_stitch", False)
                ),
                "brand_content_toggle": bool(job_options.get("tiktok_brand_content", False)),
                "brand_organic_toggle": bool(job_options.get("tiktok_brand_organic", False)),
                "is_aigc": bool(
                    job_options.get("tiktok_is_aigc", shared_env("TIKTOK_IS_AIGC", "1") != "0")
                ),
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": total_size,
                "chunk_size": chunk_size,
                "total_chunk_count": chunk_count,
            },
        },
        timeout=DEFAULT_REQUEST_TIMEOUT,
    )
    init_payload = _response_json(init_response, "TikTok publish initialization")
    init_error = init_payload.get("error") if isinstance(init_payload.get("error"), dict) else {}
    if init_error.get("code") not in {None, "", "ok"}:
        raise PublicationDeliveryError(f"TikTok publish initialization: {init_error}")
    data = init_payload.get("data") if isinstance(init_payload.get("data"), dict) else {}
    publish_id = str(data.get("publish_id") or "")
    upload_url = str(data.get("upload_url") or "")
    if not publish_id or not upload_url:
        raise PublicationDeliveryError("TikTok did not return publish_id/upload_url.")
    mime_type = mimetypes.guess_type(video_path.name)[0] or "video/mp4"
    with video_path.open("rb") as handle:
        for index in range(chunk_count):
            start = index * chunk_size
            bytes_to_read = total_size - start if index == chunk_count - 1 else chunk_size
            payload = handle.read(bytes_to_read)
            end = start + len(payload) - 1
            upload_response = requests.put(
                upload_url,
                headers={
                    "Content-Type": mime_type,
                    "Content-Length": str(len(payload)),
                    "Content-Range": f"bytes {start}-{end}/{total_size}",
                },
                data=payload,
                timeout=DEFAULT_REQUEST_TIMEOUT,
            )
            if not upload_response.ok:
                raise PublicationDeliveryError(
                    f"TikTok video upload chunk {index + 1}/{chunk_count}: HTTP {upload_response.status_code}."
                )
    return publish_id


def _vk_error_message(payload: dict[str, Any], context: str) -> None:
    error = payload.get("error")
    if not isinstance(error, dict):
        return
    code = error.get("error_code")
    message = str(error.get("error_msg") or "VK API error")
    suffix = f" (code {code})" if code is not None else ""
    raise PublicationDeliveryError(f"{context}: {message}{suffix}")


def _vk_credentials_project(project_slug: str) -> str:
    source = project_env(project_slug, "VK_USER_CREDENTIALS_PROJECT")
    if not source or source == project_slug:
        return project_slug
    expected = project_env(project_slug, "VK_USER_ID")
    if not expected.isdigit() or expected != project_env(source, "VK_USER_ID"):
        raise PublicationDeliveryError("Shared VK OAuth requires the same explicit VK_USER_ID in both projects.")
    if project_env(source, "VK_USER_CREDENTIALS_PROJECT") not in ("", source):
        raise PublicationDeliveryError("Chained VK OAuth sharing is not supported.")
    return source


def _vk_access_token(project_slug: str) -> str:
    source = _vk_credentials_project(project_slug)
    with locked_vk_credentials(source):
        return _vk_access_token_locked(source)


def _vk_access_token_locked(project_slug: str) -> str:
    client_id = project_env(project_slug, "VK_CLIENT_ID")
    refresh_token = project_env(project_slug, "VK_REFRESH_TOKEN")
    device_id = project_env(project_slug, "VK_DEVICE_ID")
    redirect_uri = project_env(project_slug, "VK_REDIRECT_URI")
    if not all((client_id, refresh_token, device_id, redirect_uri)):
        token = project_env(project_slug, "VK_ACCESS_TOKEN")
        if not token:
            raise PublicationDeliveryError("VK user OAuth credentials are not configured.")
        return token

    state = secrets.token_urlsafe(32)
    response = requests.post(
        "https://id.vk.ru/oauth2/auth",
        params={
            "grant_type": "refresh_token",
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "device_id": device_id,
            "state": state,
        },
        data={"refresh_token": refresh_token},
        timeout=DEFAULT_REQUEST_TIMEOUT,
    )
    payload = _response_json(response, "VK ID OAuth refresh")
    if payload.get("error"):
        raise PublicationDeliveryError(
            f"VK ID OAuth refresh: {payload.get('error_description') or payload.get('error')}"
        )
    if str(payload.get("state") or "") != state:
        raise PublicationDeliveryError("VK ID OAuth refresh returned an invalid state.")
    access_token = str(payload.get("access_token") or "").strip()
    rotated_refresh_token = str(payload.get("refresh_token") or "").strip()
    if not access_token or not rotated_refresh_token:
        raise PublicationDeliveryError("VK ID OAuth refresh returned incomplete credentials.")
    values = {"VK_ACCESS_TOKEN": access_token, "VK_REFRESH_TOKEN": rotated_refresh_token}
    returned_device_id = str(payload.get("device_id") or "").strip()
    if returned_device_id:
        values["VK_DEVICE_ID"] = returned_device_id
    set_project_secrets(project_slug, values)
    return access_token


def _verify_vk_identity(project_slug: str, *, token: str, group_id: str, api_version: str) -> None:
    expected_user_id = project_env(project_slug, "VK_USER_ID").strip()
    expected_screen_name = project_env(project_slug, "VK_USER_SCREEN_NAME").lstrip("@").lower()
    user_response = requests.post(
        "https://api.vk.ru/method/users.get",
        data={"access_token": token, "v": api_version, "fields": "screen_name"},
        timeout=DEFAULT_REQUEST_TIMEOUT,
    )
    user_payload = _response_json(user_response, "VK users.get")
    _vk_error_message(user_payload, "VK users.get")
    users = user_payload.get("response") if isinstance(user_payload.get("response"), list) else []
    user = users[0] if users and isinstance(users[0], dict) else {}
    actual_user_id = str(user.get("id") or "").strip()
    actual_screen_name = str(user.get("screen_name") or "").lstrip("@").lower()
    if expected_user_id and actual_user_id != expected_user_id:
        raise PublicationDeliveryError(
            f"VK token belongs to user {actual_user_id or 'unknown'}, expected {expected_user_id}."
        )
    if not expected_user_id and (
        not expected_screen_name or actual_screen_name != expected_screen_name
    ):
        raise PublicationDeliveryError(
            f"VK token belongs to @{actual_screen_name or 'unknown'}, expected @{expected_screen_name or 'unconfigured'}."
        )

    group_response = requests.post(
        "https://api.vk.ru/method/groups.getById",
        data={
            "access_token": token,
            "v": api_version,
            "group_id": group_id,
        },
        timeout=DEFAULT_REQUEST_TIMEOUT,
    )
    group_payload = _response_json(group_response, "VK groups.getById")
    _vk_error_message(group_payload, "VK groups.getById")
    response = group_payload.get("response") if isinstance(group_payload.get("response"), dict) else {}
    groups = response.get("groups") if isinstance(response.get("groups"), list) else []
    group = next(
        (
            item
            for item in groups
            if isinstance(item, dict) and str(item.get("id") or "") == str(group_id)
        ),
        None,
    )
    if not isinstance(group, dict):
        raise PublicationDeliveryError(
            f"VK did not return configured group {group_id}."
        )


def _vk_call(method: str, token: str, api_version: str, **params) -> dict:
    # Never include VK's request_params (which contain access_token) in errors.
    try:
        response = requests.post(
            f"https://api.vk.ru/method/{method}",
            data={"access_token": token, "v": api_version, **params},
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise PublicationDeliveryError(f"VK {method}: response unavailable.") from None
    if not isinstance(payload, dict):
        raise PublicationDeliveryError(f"VK {method}: invalid response.")
    _vk_error_message(payload, f"VK {method}")
    if not response.ok or not isinstance(payload.get("response"), dict):
        raise PublicationDeliveryError(f"VK {method}: incomplete response.")
    return payload["response"]


def _vk_video_item(token: str, api_version: str, external_id: str) -> dict | None:
    owner_id, _, video_id = str(external_id or "").partition("_")
    if not owner_id or not video_id.isdigit():
        return None
    items = _vk_call(
        "video.get",
        token,
        api_version,
        owner_id=owner_id,
        videos=external_id,
        extended=0,
    ).get("items", [])
    return next(
        (
            item
            for item in items
            if isinstance(item, dict)
            and f"{item.get('owner_id')}_{item.get('id')}" == external_id
        ),
        None,
    )


def _vk_video_is_corrupt(item: dict | None) -> bool:
    title = str((item or {}).get("title") or "").strip().casefold()
    return any(marker in title for marker in ("повреж", "corrupt", "damaged"))


def _vk_upload_is_stale(
    payload: dict,
    *,
    now: datetime | None = None,
    after: timedelta = timedelta(minutes=30),
) -> bool:
    # A slow transfer can itself take longer than the processing window.
    raw = str(payload.get("vk_upload_finished_at") or payload.get("vk_upload_started_at") or "").strip()
    if not raw:
        return False
    try:
        started_at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return current - started_at >= after


def _vk_may_replace_pending_upload(payload: dict) -> bool:
    return (
        not payload.get("vk_upload_confirmed")
        and not payload.get("vk_video_recovery_profile")
        and _vk_upload_is_stale(payload)
    )


def _vk_recovery_processing_timed_out(payload: dict) -> bool:
    """Stop polling a confirmed or recovery upload that VK hasn't transcoded.

    An unconfirmed first upload may be replaced once using the selected delivery
    quality.  That recovery upload must never be replaced again: doing so made
    invisible duplicate video objects while VK kept returning ``processing=1``.
    After two hours an explicit retry remains useful as a read-only recheck of
    the same ID, but the background queue should no longer poll every few
    minutes indefinitely.
    """

    return bool(payload.get("vk_video_recovery_profile") or payload.get("vk_upload_confirmed")) and _vk_upload_is_stale(
        payload,
        after=timedelta(hours=2),
    )


def _vk_raise_processing_wait(payload: dict) -> None:
    if _vk_recovery_processing_timed_out(payload):
        raise PublicationNeedsReview(
            "VK did not finish processing the uploaded video within 2 hours. "
            "No wall post was created. Retry only this platform to recheck the "
            "same saved video ID; it will not upload another copy."
        )
    raise PublicationDeliveryError(
        "VK is still processing the uploaded video. Retry only this platform "
        "after processing completes."
    )


def _vk_story_files(job: PublicationJob) -> list[Path]:
    """Keep the whole video, in conservative <15s / <10MB story parts."""
    from .ai_approval_service import _resolve_ffmpeg, _video_duration_seconds

    source = Path(job.video_path)
    duration = _video_duration_seconds(source)
    ffmpeg = _resolve_ffmpeg()
    if not duration or not math.isfinite(duration) or duration <= 0 or not ffmpeg:
        raise PublicationDeliveryError("VK Stories: cannot read video duration or find ffmpeg.")
    directory = source.parent / f"vk-stories-{job.id}"
    directory.mkdir(exist_ok=True)
    parts = []
    for index in range(math.ceil(duration / 14)):
        destination = directory / f"part-{index + 1:03d}.mp4"
        temporary = directory / f".{uuid.uuid4().hex}.mp4"
        try:
            subprocess.run([
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", str(index * 14),
                "-i", str(source), "-t", str(min(14, duration - index * 14)),
                "-map", "0:v:0", "-map", "0:a:0?",
                "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                       "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30",
                "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
                "-b:v", "2500k", "-maxrate", "3000k", "-bufsize", "6000k",
                "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-movflags", "+faststart",
                str(temporary),
            ], check=True, capture_output=True, timeout=600)
            actual_duration = _video_duration_seconds(temporary)
            if (not temporary.is_file() or not 0 < temporary.stat().st_size <= 10 * 1024**2
                    or not actual_duration or not 0 < actual_duration <= 15):
                raise PublicationDeliveryError("VK Stories: encoded part exceeds media limits.")
            temporary.replace(destination)
        except (subprocess.SubprocessError, OSError):
            raise PublicationDeliveryError("VK Stories: video preparation failed.") from None
        finally:
            temporary.unlink(missing_ok=True)
        parts.append(destination)
    return parts


def _publish_vk_stories(job: PublicationJob, token: str, group_id: str, version: str,
                        persist: Callable[[], None]) -> None:
    parts = [dict(part) for part in (job.payload_json or {}).get("vk_story_parts", [])]

    def save() -> None:
        job.payload_json = {**(job.payload_json or {}), "vk_story_parts": [dict(p) for p in parts]}
        persist()

    if not parts:
        parts = [{"path": str(path)} for path in _vk_story_files(job)]
        if not parts:
            raise PublicationDeliveryError("VK Stories: no video parts were prepared.")
        save()
    for part in parts:
        if part.get("verified"):
            continue
        if not part.get("id"):
            if part.get("save_started_at"):
                raise PublicationNeedsReview("VK Stories: previous save outcome is unknown; check stories before retrying.")
            if not part.get("upload_result"):
                if part.get("upload_started_at"):
                    # Uploading to the story server alone cannot make a story
                    # visible: that requires a subsequent `stories.save` with
                    # the opaque upload result.  If that response was lost, we
                    # can safely recover only after confirming that the group
                    # has no active stories at all.  With any active story we
                    # cannot prove it is unrelated, so remain conservative.
                    current = _vk_call(
                        "stories.get", token, version, owner_id=f"-{group_id}", extended=1,
                    )
                    if current.get("items"):
                        raise PublicationNeedsReview(
                            "VK Stories: previous upload outcome is unknown and active stories exist; "
                            "automatic repeat is blocked."
                        )
                    part.pop("upload_started_at", None)
                    part["upload_recovery_checked_at"] = datetime.now(timezone.utc).isoformat()
                    save()
                path = Path(part["path"])
                if not path.is_file():
                    raise PublicationDeliveryError("VK Stories: prepared video part is missing.")
                server = _vk_call("stories.getVideoUploadServer", token, version,
                                  group_id=group_id, add_to_news=1)
                url = str(server.get("upload_url") or "")
                parsed = urlparse(url)
                if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                    raise PublicationDeliveryError("VK Stories: invalid upload URL.")
                part["upload_started_at"] = datetime.now(timezone.utc).isoformat()
                save()
                try:
                    with path.open("rb") as handle:
                        response = requests.post(url, files={"video_file": (path.name, handle, "video/mp4")},
                                                 timeout=DEFAULT_REQUEST_TIMEOUT, allow_redirects=False)
                    result = response.json()
                    data = result.get("response") if isinstance(result, dict) else None
                    upload_result = data.get("upload_result") if isinstance(data, dict) else None
                    if not response.ok or not isinstance(upload_result, str) or not upload_result:
                        raise ValueError("Missing upload result")
                except (requests.RequestException, ValueError):
                    raise PublicationNeedsReview("VK Stories: upload was not confirmed; check before retrying.") from None
                part["upload_result"] = upload_result
                save()
            part["save_started_at"] = datetime.now(timezone.utc).isoformat()
            save()
            # Even an error can be ambiguous after a write; never repeat save blindly.
            try:
                data = _vk_call("stories.save", token, version, upload_results=part["upload_result"])
            except PublicationDeliveryError:
                raise PublicationNeedsReview("VK Stories: save not confirmed; check stories before retrying.") from None
            items = data.get("items") or []
            if (len(items) != 1 or not isinstance(items[0], dict)
                    or str(items[0].get("owner_id")) != f"-{group_id}"
                    or not str(items[0].get("id") or "").isdigit()):
                raise PublicationNeedsReview("VK Stories: unexpected saved story owner/ID; check before retrying.")
            part["id"] = f"-{group_id}_{items[0]['id']}"
            part["url"] = f"https://vk.com/story{part['id']}"
            part.pop("upload_result", None)
            save()
        if not str(part["id"]).startswith(f"-{group_id}_"):
            raise PublicationNeedsReview("VK Stories: saved story belongs to another community.")
        data = _vk_call("stories.getById", token, version, stories=part["id"])
        item = next((s for s in data.get("items", [])
                     if f"{s.get('owner_id')}_{s.get('id')}" == part["id"]), None)
        if (not item or item.get("type") != "video" or item.get("is_deleted")
                or item.get("is_expired") or not item.get("video")):
            raise PublicationNeedsReview("VK Stories: saved story video not verified; retry checks it without reposting.")
        part["verified"] = True
        save()


class _VKVideoUpload:
    """Stream one fixed-length multipart request without buffering the whole MP4.

    requests' files= sends one large bytes object. The socket write timeout
    then applies to the whole video, even while the upload is progressing.
    """

    def __init__(self, handle: BinaryIO):
        self.handle = handle
        boundary = secrets.token_hex(24)
        self.content_type = f"multipart/form-data; boundary={boundary}"
        self.header = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="video_file"; filename="video.mp4"\r\n'
            "Content-Type: video/mp4\r\n\r\n"
        ).encode("ascii")
        self.footer = f"\r\n--{boundary}--\r\n".encode("ascii")
        self.size = os.fstat(handle.fileno()).st_size

    def __len__(self) -> int:
        return len(self.header) + self.size + len(self.footer)

    def __iter__(self):
        yield self.header
        remaining = self.size
        while remaining:
            chunk = self.handle.read(min(remaining, 256 * 1024))
            if not chunk:
                raise PublicationDeliveryError("VK video file was truncated during upload.")
            remaining -= len(chunk)
            yield chunk
        yield self.footer


def _publish_vk(job: PublicationJob, project_slug: str, persist: Callable[[], None]) -> str:
    language = str(job.language or "ru").upper()
    group_id = project_env(project_slug, f"VK_GROUP_ID_{language}")
    if not group_id.isdigit() or int(group_id) <= 0:
        raise PublicationDeliveryError("VK community ID is invalid.")
    community_token = project_env(project_slug, f"VK_COMMUNITY_TOKEN_{language}")
    if not community_token:
        raise PublicationDeliveryError("VK community wall token is not configured.")
    api_version = shared_env("VK_API_VERSION", "5.199")
    payload = job.payload_json or {}
    if payload.get("vk_group_id") and str(payload["vk_group_id"]) != group_id:
        raise PublicationNeedsReview("VK community changed after submission; retry blocked.")
    # With a community token, no group_id means the token's own community.
    groups = _vk_call("groups.getById", community_token, api_version).get("groups", [])
    if len(groups) != 1 or str(groups[0].get("id")) != group_id:
        raise PublicationDeliveryError("VK wall token belongs to a different community.")

    def save(**values) -> None:
        job.payload_json = {**(job.payload_json or {}), **values}
        persist()

    def reset_failed_video(external_id: str, reason: str) -> None:
        current = dict(job.payload_json or {})
        failed_ids = [str(value) for value in current.get("vk_failed_video_external_ids", []) if value]
        if external_id and external_id not in failed_ids:
            failed_ids.append(external_id)
        for key in (
            "vk_allocated_video_id",
            "vk_video_external_id",
            "vk_upload_started_at",
            "vk_upload_finished_at",
            "vk_upload_confirmed",
            "vk_upload_error_type",
            "vk_video_processing",
            "external_post_url",
        ):
            current.pop(key, None)
        current.update(
            {
                "vk_failed_video_external_ids": failed_ids,
                "vk_video_recovery_profile": True,
                "vk_video_recovery_reason": reason,
            }
        )
        job.external_post_id = None
        job.payload_json = current
        persist()

    save(vk_group_id=group_id)
    payload = job.payload_json or {}
    external_id = str(payload.get("vk_video_external_id") or job.external_post_id or "")
    video_ready_checked = False
    token = None
    identity_verified = False
    if external_id:
        owner, _, video = external_id.partition("_")
        if owner != f"-{group_id}" or not video.isdigit():
            raise PublicationNeedsReview("Saved VK video does not belong to the configured community.")
        # Never attach an asset which VK has not finished transcoding. Older
        # versions checked only the lost-response recovery path, so a normal
        # upload could reach wall.post while still pending and leave a blank or
        # explicitly damaged attachment on the wall.
        if not payload.get("vk_wall_post_id") and not payload.get("vk_wall_create_started_at"):
            token = token or _vk_access_token(project_slug)
            item = _vk_video_item(token, api_version, external_id)
            if item is None:
                raise PublicationNeedsReview(
                    "Saved VK video could not be checked; automatic re-upload is blocked."
                )
            if _vk_video_is_corrupt(item):
                reset_failed_video(external_id, "vk_reported_corrupt")
                external_id = ""
                payload = job.payload_json or {}
            elif bool(item.get("processing")):
                if _vk_may_replace_pending_upload(payload):
                    reset_failed_video(external_id, "processing_timeout")
                    external_id = ""
                    payload = job.payload_json or {}
                else:
                    save(
                        vk_video_processing=True,
                        external_post_url=f"https://vk.com/video{external_id}",
                    )
                    _vk_raise_processing_wait(job.payload_json or {})
            else:
                save(vk_video_processing=False)
                video_ready_checked = True
    if not external_id:
        allocated_id = str(payload.get("vk_allocated_video_id") or "")
        if allocated_id:
            owner, _, video = allocated_id.partition("_")
            if owner != f"-{group_id}" or not video.isdigit():
                raise PublicationNeedsReview("Allocated VK video does not belong to the configured community.")
            # An upload response can be lost after VK has already created the
            # video. Verify the exact pre-allocated ID instead of uploading the
            # bytes again; a second upload could become a duplicate publication.
            token = token or _vk_access_token(project_slug)
            try:
                item = _vk_video_item(token, api_version, allocated_id)
            except PublicationDeliveryError:
                raise PublicationNeedsReview("Allocated VK video could not be checked; automatic re-upload is blocked.") from None
            if item is None:
                raise PublicationNeedsReview("Allocated VK video was not found; automatic re-upload is blocked.")
            # `video.save` allocates an ID before VK has finished transcoding.
            # Posting that pending asset to the wall can leave a broken or blank
            # attachment, so retain the exact saved ID and wait for the next
            # explicit retry instead of publishing prematurely.
            if _vk_video_is_corrupt(item):
                reset_failed_video(allocated_id, "vk_reported_corrupt")
                payload = job.payload_json or {}
            elif bool(item.get("processing")):
                if _vk_may_replace_pending_upload(payload):
                    reset_failed_video(allocated_id, "processing_timeout")
                    payload = job.payload_json or {}
                else:
                    save(vk_video_processing=True, vk_video_external_id=allocated_id,
                         external_post_url=f"https://vk.com/video{allocated_id}")
                    _vk_raise_processing_wait(job.payload_json or {})
            else:
                external_id = allocated_id
                job.external_post_id = external_id
                save(vk_video_processing=False, vk_video_external_id=external_id,
                     external_post_url=f"https://vk.com/video{external_id}")
                video_ready_checked = True
        payload = job.payload_json or {}
        if payload.get("vk_upload_started_at"):
            if not external_id:
                raise PublicationNeedsReview("Previous VK upload outcome is unknown. Check the saved video ID before retrying.")
        if not external_id:
            token = token or _vk_access_token(project_slug)
            _verify_vk_identity(project_slug, token=token, group_id=group_id, api_version=api_version)
            identity_verified = True
            video_path = original_or_reduced_video(job)
            # Persist before the first remote write: an interruption must not re-upload.
            save(vk_upload_started_at=datetime.now(timezone.utc).isoformat(), vk_upload_finished_at=None,
                 vk_upload_confirmed=False, vk_upload_error_type=None)
            try:
                data = _vk_call(
                    "video.save", token, api_version, group_id=group_id,
                    name=str(job.title or job.description or "Video")[:128],
                    description=str(job.description or ""), wallpost=0,
                )
                upload_url = str(data.get("upload_url") or "")
                parsed = urlparse(upload_url)
                if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                    raise PublicationDeliveryError("VK returned an invalid upload URL.")
                if str(data.get("owner_id")) != f"-{group_id}" or not str(data.get("video_id", "")).isdigit():
                    raise PublicationDeliveryError("VK returned an unexpected upload owner/video ID.")
                save(vk_allocated_video_id=f"{data['owner_id']}_{data['video_id']}")
                with video_path.open("rb") as handle:
                    body = _VKVideoUpload(handle)
                    response = requests.post(
                        upload_url, data=body, headers={"Content-Type": body.content_type},
                        timeout=VK_VIDEO_UPLOAD_TIMEOUT, allow_redirects=False,
                    )
                uploaded = response.json()
                if not 200 <= response.status_code < 300 or not isinstance(uploaded, dict) or uploaded.get("error"):
                    raise PublicationDeliveryError("VK video upload was not confirmed.")
                if str(uploaded.get("owner_id")) != f"-{group_id}" or str(uploaded.get("video_id")) != str(data["video_id"]):
                    raise PublicationDeliveryError("VK upload returned an unexpected video ID.")
            except (PublicationDeliveryError, requests.RequestException, ValueError) as exc:
                # The exception text may contain the signed upload URL.
                save(vk_upload_error_type=type(exc).__name__,
                     vk_upload_finished_at=datetime.now(timezone.utc).isoformat())
                # `video.save` gives us the exact destination ID before bytes are
                # uploaded. A proxy timeout or malformed upload response can still
                # mean VK accepted those bytes. Reconcile that one ID immediately;
                # never allocate/upload a second video just because the response was
                # lost.
                allocated_id = str((job.payload_json or {}).get("vk_allocated_video_id") or "")
                try:
                    item = _vk_video_item(token, api_version, allocated_id) if allocated_id else None
                except PublicationDeliveryError:
                    item = None
                if item is None:
                    raise PublicationNeedsReview(
                        "VK upload not confirmed. Check the saved upload stage; automatic re-upload is blocked."
                    ) from None
                external_id = allocated_id
                job.external_post_id = external_id
                save(
                    vk_video_external_id=external_id,
                    vk_video_processing=bool(item.get("processing")),
                    external_post_url=f"https://vk.com/video{external_id}",
                )
                if bool(item.get("processing")):
                    raise PublicationDeliveryError(
                        "VK upload not confirmed. The allocated video ID is still processing. "
                        "Retry only this platform after processing completes."
                    ) from None
                video_ready_checked = True
            else:
                external_id = f"{data['owner_id']}_{data['video_id']}"
                job.external_post_id = external_id
                save(vk_video_external_id=external_id, vk_upload_confirmed=True,
                     vk_upload_finished_at=datetime.now(timezone.utc).isoformat(),
                     external_post_url=f"https://vk.com/video{external_id}")

    # A successful upload response still means only that VK accepted the
    # bytes. Verify transcoding before wall.post; an explicit retry can resume
    # from this exact ID without uploading another copy.
    payload = job.payload_json or {}
    if (
        not payload.get("vk_wall_post_id")
        and not payload.get("vk_wall_create_started_at")
        and not video_ready_checked
    ):
        token = token or _vk_access_token(project_slug)
        item = _vk_video_item(token, api_version, external_id)
        if item is None:
            raise PublicationNeedsReview("Uploaded VK video could not be verified; retry will not re-upload it.")
        if _vk_video_is_corrupt(item):
            reset_failed_video(external_id, "vk_reported_corrupt")
            raise PublicationDeliveryError(
                "VK rejected the uploaded video. Retry only this platform to use the safer delivery profile."
            )
        if bool(item.get("processing")):
            save(vk_video_processing=True, external_post_url=f"https://vk.com/video{external_id}")
            _vk_raise_processing_wait(job.payload_json or {})
        save(vk_video_processing=False)

    payload = job.payload_json or {}
    post_id = payload.get("vk_wall_post_id")
    if not post_id:
        if payload.get("vk_wall_create_started_at"):
            raise PublicationNeedsReview("VK wall request outcome is unknown. Check the wall before retrying; video will not be uploaded again.")
        token = token or _vk_access_token(project_slug)
        if not identity_verified:
            _verify_vk_identity(project_slug, token=token, group_id=group_id, api_version=api_version)
        guid = f"content-fabric-wall-{job.id}"
        save(vk_wall_publish_guid=guid, vk_wall_create_started_at=datetime.now(timezone.utc).isoformat())
        try:
            # Decode separately to distinguish an explicit rejection from an unknown outcome.
            response = requests.post("https://api.vk.ru/method/wall.post", data={
                "access_token": token, "v": api_version, "owner_id": f"-{group_id}",
                "from_group": 1, "message": str(job.description or ""),
                "attachments": f"video{external_id}", "guid": guid,
            }, timeout=DEFAULT_REQUEST_TIMEOUT)
            result = response.json()
        except (requests.RequestException, ValueError):
            raise PublicationNeedsReview("VK wall response unavailable. Check the wall before retrying.") from None
        if isinstance(result, dict) and isinstance(result.get("error"), dict):
            save(vk_wall_create_started_at=None)
            try:
                _vk_error_message(result, "VK wall.post")
            except PublicationDeliveryError as exc:
                save(vk_wall_post_error=str(exc))
                raise
        post_id = (result.get("response") or {}).get("post_id") if isinstance(result, dict) and isinstance(result.get("response"), dict) else None
        if not response.ok or not str(post_id or "").isdigit():
            raise PublicationNeedsReview("VK wall post ID missing. Check the wall before retrying.")
        save(vk_wall_post_id=str(post_id), external_post_url=f"https://vk.com/wall-{group_id}_{post_id}",
             vk_wall_post_error=None)

    # A returned post ID is not sufficient: VK can silently drop attachments.
    token = token or _vk_access_token(project_slug)
    wall = _vk_call("wall.get", token, api_version, owner_id=f"-{group_id}", count=100, filter="owner")
    post = next((p for p in wall.get("items", []) if str(p.get("id")) == str(post_id)), None)
    videos = [(a.get("video") or {}) for a in (post or {}).get("attachments", []) if a.get("type") == "video"]
    if (not post or str(post.get("owner_id")) != f"-{group_id}"
            or str(post.get("from_id")) != f"-{group_id}"
            or not any(f"{v.get('owner_id')}_{v.get('id')}" == external_id for v in videos)
            or str(post.get("text") or "").replace("\r\n", "\n") != str(job.description or "").replace("\r\n", "\n")):
        raise PublicationNeedsReview("VK wall post exists but its video/text was not verified. Inspect the saved post link; retry only verifies it.")
    save(vk_wall_post_verified=True)
    if (job.payload_json or {}).get("vk_stories"):
        # VK's public Stories API uploads a new story media file.  It does not
        # expose the product action the creator asked for: sharing the already
        # published clip to a story.  Treat the checkbox as a follow-up action
        # and keep the successful clip/wall delivery successful; uploading the
        # MP4 again here creates a separate, misleading story publication.
        save(
            vk_story_share_mode="manual_clip_repost",
            vk_story_share_status="required",
            vk_story_share_source_url=f"https://vk.com/clip{external_id}",
        )
    return external_id


def publish_publication_job(job_id: str | uuid.UUID) -> dict[str, Any]:
    with SessionLocal() as session:
        job = session.scalar(
            select(PublicationJob)
            .where(PublicationJob.id == uuid.UUID(str(job_id)))
            .with_for_update()
        )
        if job is None:
            raise PublicationDeliveryError(f"Publication job not found: {job_id}")
        if job.status == PUBLICATION_STATUS_PUBLISHED:
            return {"job_id": str(job.id), "status": job.status, "external_post_id": job.external_post_id}
        if job.status == PUBLICATION_STATUS_PUBLISHING:
            return {"job_id": str(job.id), "status": job.status}
        # A stale task from an earlier queue scan must not retry a terminal
        # Instagram failure. A deliberate admin retry first marks it approved.
        if job.platform == "instagram":
            if job.status not in (PUBLICATION_STATUS_APPROVED, PUBLICATION_STATUS_SCHEDULED):
                return {"job_id": str(job.id), "status": job.status}
            if job.status == PUBLICATION_STATUS_APPROVED:
                job.payload_json = {k: v for k, v in (job.payload_json or {}).items()
                                    if k not in ("instagram_alert", "instagram_retries")}

        def commit_error(exc=None, *, review=False):
            if job.status in (PUBLICATION_STATUS_FAILED, PUBLICATION_STATUS_NEEDS_MANUAL_ACTION):
                instagram_retry.record_failure(job, exc, review=review)
            session.commit()
            return {"job_id": str(job.id), "status": job.status, "error": job.publish_error}

        duplicate_of_bundle = str(
            (job.payload_json or {}).get("duplicate_of_bundle") or ""
        ).strip()
        if duplicate_of_bundle:
            job.status = PUBLICATION_STATUS_NEEDS_MANUAL_ACTION
            job.publish_error = (
                f"Duplicate publication blocked: identical media already belongs to bundle "
                f"{duplicate_of_bundle}."
            )
            return commit_error()
        payload = job.payload_json or {}
        run_id = str(payload.get("run_id") or "").strip()
        video_sha256 = str(payload.get("selected_video_sha256") or payload.get("video_sha256") or "").strip()
        if run_id or video_sha256:
            published_candidates = session.scalars(
                select(PublicationJob).where(
                    PublicationJob.project_id == job.project_id,
                    PublicationJob.platform == job.platform,
                    PublicationJob.language == job.language,
                    PublicationJob.account_key == job.account_key,
                    PublicationJob.status == PUBLICATION_STATUS_PUBLISHED,
                    PublicationJob.id != job.id,
                )
            ).all()
            instagram_trial = bool(payload.get("instagram_trial"))
            for published in published_candidates:
                published_payload = published.payload_json or {}
                if bool(published_payload.get("instagram_trial")) != instagram_trial:
                    continue
                same_run = (
                    run_id
                    and str(published_payload.get("run_id") or "").strip() == run_id
                )
                same_video = (
                    video_sha256
                    and video_sha256 in {published_payload.get("selected_video_sha256"),
                                         published_payload.get("video_sha256")}
                )
                if not (same_run or same_video):
                    continue
                original_bundle = str(published.bundle_key or published.id)
                job.payload_json = {
                    **payload,
                    "duplicate_of_bundle": original_bundle,
                    "duplicate_reason": (
                        "same source run" if same_run else "identical video SHA-256"
                    ),
                }
                job.status = PUBLICATION_STATUS_NEEDS_MANUAL_ACTION
                job.publish_error = (
                    "Duplicate publication blocked: this platform/language already "
                    f"published the same source in bundle {original_bundle}."
                )
                return commit_error()
        predecessor_id = str((job.payload_json or {}).get("publish_after_job_id") or "").strip()
        if predecessor_id:
            try:
                predecessor_uuid = uuid.UUID(predecessor_id)
            except ValueError:
                predecessor_uuid = None
            predecessor = (
                session.scalar(select(PublicationJob).where(PublicationJob.id == predecessor_uuid))
                if predecessor_uuid is not None
                else None
            )
            if predecessor is None:
                job.status = PUBLICATION_STATUS_NEEDS_MANUAL_ACTION
                job.publish_error = "Previous publication in the sequence was not found."
                return commit_error()
            if predecessor.status != PUBLICATION_STATUS_PUBLISHED:
                if predecessor.status in {
                    PUBLICATION_STATUS_FAILED,
                    PUBLICATION_STATUS_NEEDS_MANUAL_ACTION,
                }:
                    job.status = PUBLICATION_STATUS_NEEDS_MANUAL_ACTION
                job.publish_error = (
                    f"Waiting for previous publication {predecessor.id}: {predecessor.status}."
                )
                return commit_error()
        now = datetime.now(timezone.utc)
        scheduled_at = job.scheduled_at
        if scheduled_at is not None and scheduled_at.tzinfo is None:
            scheduled_at = scheduled_at.replace(tzinfo=timezone.utc)
        if scheduled_at is not None and scheduled_at > now:
            return {"job_id": str(job.id), "status": PUBLICATION_STATUS_SCHEDULED, "scheduled_at": scheduled_at.isoformat()}
        if job.platform == "tiktok":
            pinned = (job.payload_json or {}).get("tiktok_provider")
            configured = project_env(job.project.slug, "TIKTOK_PROVIDER", "direct")
            if pinned and pinned != configured:
                job.status = PUBLICATION_STATUS_NEEDS_MANUAL_ACTION
                job.publish_error = "TikTok provider changed after submission. Reconcile the old publication before retrying."
                return commit_error()
        readiness = platform_readiness(job.project.slug, job.platform, job.language)
        if not readiness.ready:
            job.status = PUBLICATION_STATUS_NEEDS_MANUAL_ACTION
            job.publish_error = readiness.note or f"Missing configuration: {', '.join(readiness.missing)}"
            return commit_error()
        video_path = Path(job.video_path)
        vk_uploaded = job.platform == "vk" and bool((job.payload_json or {}).get("vk_video_external_id") or job.external_post_id)
        if not video_path.is_file() and not vk_uploaded:
            job.status = PUBLICATION_STATUS_FAILED
            job.publish_error = f"Video file not found: {video_path}"
            return commit_error()
        job.status = PUBLICATION_STATUS_PUBLISHING
        job.publish_error = None
        job.attempt_count = int(job.attempt_count or 0) + 1
        if job.platform == "tiktok":
            payload = job.payload_json or {}
            # Pin the transport for retries even if project settings later change.
            job.payload_json = {**payload, "tiktok_provider": payload.get("tiktok_provider")
                                or project_env(job.project.slug, "TIKTOK_PROVIDER", "direct")}
        session.commit()
        try:
            if not vk_uploaded and prepare_publication_master(job):
                session.commit()
            if job.platform == "tiktok" and job.payload_json.get("tiktok_provider") == "zernio":
                external_post_id = zernio_publisher.publish(job, job.project.slug, session.commit)
            elif job.platform == "vk":
                external_post_id = _publish_vk(job, job.project.slug, session.commit)
            elif job.platform == "instagram":
                external_post_id = _publish_instagram(job, job.project.slug, session.commit)
            else:
                external_post_id = {
                    "youtube": lambda current_job, current_slug: _publish_youtube(
                        current_job, current_slug, session.commit
                    ),
                    "tiktok": _publish_tiktok,
                }[job.platform](job, job.project.slug)
        except (PublicationNeedsReview, zernio_publisher.ZernioPending, zernio_publisher.ZernioNeedsReview) as exc:
            job.status = (PUBLICATION_STATUS_PUBLISHING if isinstance(exc, zernio_publisher.ZernioPending)
                          else PUBLICATION_STATUS_NEEDS_MANUAL_ACTION)
            if not isinstance(exc, zernio_publisher.ZernioPending):
                job.scheduled_at = None
            job.publish_error = str(exc)[:4000]
            return commit_error(exc, review=True)
        except Exception as exc:
            # VK may need several minutes to transcode an accepted upload. Keep
            # polling the exact saved video ID through the normal due queue;
            # presenting this provider-side wait as a failure invites unsafe
            # manual retries and duplicate video allocations.
            vk_processing = (
                job.platform == "vk"
                and isinstance(exc, PublicationDeliveryError)
                and bool((job.payload_json or {}).get("vk_video_processing"))
            )
            job.status = (
                PUBLICATION_STATUS_SCHEDULED if vk_processing else PUBLICATION_STATUS_FAILED
            )
            if vk_processing:
                job.scheduled_at = datetime.now(timezone.utc) + timedelta(minutes=5)
            job.publish_error = f"{type(exc).__name__}: {exc}"[:4000]
            if job.platform == "instagram" and isinstance(exc, requests.RequestException):
                job.publish_error = f"Instagram network error ({type(exc).__name__})"
            return commit_error(exc)
        job.status = PUBLICATION_STATUS_PUBLISHED
        job.external_post_id = str(external_post_id or "") or None
        job.published_at = datetime.now(timezone.utc)
        job.scheduled_at = None
        job.publish_error = None
        instagram_sponsor_notifications.queue_notification(job, session)
        session.commit()
        return {"job_id": str(job.id), "status": job.status, "external_post_id": job.external_post_id}


def publish_publication_jobs(job_ids: Iterable[str | uuid.UUID]) -> list[dict[str, Any]]:
    return [publish_publication_job(job_id) for job_id in job_ids]


def publish_due_publication_jobs(limit: int = 20) -> list[dict[str, Any]]:
    batch_size = max(1, int(limit or 20))
    refresh_zernio_publications(limit=limit)
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        rows = session.scalars(
            select(PublicationJob)
            .where(PublicationJob.status.in_((PUBLICATION_STATUS_APPROVED, PUBLICATION_STATUS_SCHEDULED)),
                   or_(PublicationJob.scheduled_at.is_(None), PublicationJob.scheduled_at <= now))
            .order_by(PublicationJob.created_at.asc())
            .limit(batch_size)
        ).all()
        ids = [row.id for row in rows]
    instagram_retry.deliver_alerts(SessionLocal, limit=batch_size)
    results = publish_publication_jobs(ids)
    instagram_sponsor_notifications.deliver_pending_notifications(SessionLocal, limit=batch_size)
    return results


def refresh_zernio_publications(limit: int = 20) -> None:
    """Reconcile asynchronous posts and late TikTok permalinks without publishing."""
    with SessionLocal() as session:
        jobs = session.scalars(
            select(PublicationJob).where(
                PublicationJob.platform == "tiktok",
                PublicationJob.status.in_((PUBLICATION_STATUS_PUBLISHING, PUBLICATION_STATUS_PUBLISHED)),
                PublicationJob.payload_json["tiktok_provider"].as_string() == "zernio",
                or_(
                    PublicationJob.payload_json["zernio_post_id"].as_string().is_not(None),
                    PublicationJob.updated_at < datetime.now(timezone.utc) - timedelta(minutes=15),
                ),
                PublicationJob.payload_json["external_post_url"].as_string().is_(None),
            ).order_by(PublicationJob.updated_at.asc()).limit(max(1, limit))
        ).all()
        for job in jobs:
            try:
                external_id = zernio_publisher.refresh(job, job.project.slug, session.commit)
            except zernio_publisher.ZernioPending as exc:
                job.publish_error = str(exc)
            except zernio_publisher.ZernioNeedsReview as exc:
                job.status = PUBLICATION_STATUS_NEEDS_MANUAL_ACTION
                job.publish_error = str(exc)
            except zernio_publisher.ZernioError as exc:
                if (job.payload_json or {}).get("zernio_status") in {"failed", "error", "cancelled", "canceled"}:
                    job.status = PUBLICATION_STATUS_FAILED
                job.publish_error = str(exc)
            else:
                job.status = PUBLICATION_STATUS_PUBLISHED
                job.external_post_id = external_id
                job.published_at = job.published_at or datetime.now(timezone.utc)
                job.publish_error = None
            job.updated_at = datetime.now(timezone.utc)
            session.commit()
