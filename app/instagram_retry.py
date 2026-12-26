"""Persist Instagram backoff and operator alerts in the publication job."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import requests
from sqlalchemy import select

from .models import PublicationJob
from .publication_config import shared_env
from .publication_media import PublicationDeliveryError
from .zernio_publisher import ZernioError
from .publications import PUBLICATION_STATUS_FAILED, PUBLICATION_STATUS_NEEDS_MANUAL_ACTION, PUBLICATION_STATUS_SCHEDULED

DELAYS = (2, 4, 8, 16, 32)
_TERMINAL = (PUBLICATION_STATUS_FAILED, PUBLICATION_STATUS_NEEDS_MANUAL_ACTION)
logger = logging.getLogger(__name__)


class TemporaryFailure(PublicationDeliveryError):
    pass


def transient_response(status, error):
    return (status in (408, 425, 429) or 500 <= status < 600
            or isinstance(error, dict) and (error.get("is_transient") is True
                or error.get("code") in (1, 2, 4, 17, 32, 613)
                or error.get("error_subcode") in (2207053, 2207085)))


def _transient(exc):
    if isinstance(exc, (TemporaryFailure, requests.Timeout, requests.ConnectionError,
                        requests.exceptions.ChunkedEncodingError)):
        return True
    if isinstance(exc, (ValueError, PublicationDeliveryError, ZernioError)):
        return bool(re.search(
            r"HTTP (?:408|425|429|5\d\d)\b|timed out|verification failed; retry|"
            r"media link is expiring|storage unavailable|upload failed; retry|"
            r"Zernio (?:network error|media upload failed; no post)|download (?:has )?failed|"
            r"Instagram container failed: .*\b(?:2207077|2207052|2207053)\b",
            str(exc), re.I,
        )) or isinstance(exc.__cause__, (requests.Timeout, requests.ConnectionError))
    return False


def _reason(job, state, exhausted):
    error = str(job.publish_error or "").lower()
    if state.get("publish_ambiguous") or state.get("status_code") == "PUBLISHED" or job.external_post_id:
        return "Публикация могла пройти. Проверьте профиль перед повтором, чтобы не создать дубль."
    if "2207077" in error or "2207052" in error:
        return "Meta не завершила загрузку по ссылке. Проверьте скорость и доступность видео на сервере."
    if exhausted:
        return "Все пять повторов исчерпаны. Проверьте доступность Meta и передачу файла в контроле заливки."
    if re.search(r"['\"]?code['\"]?: 190\b", error):
        return "Meta отклонила токен. Подключите аккаунт Instagram заново."
    if "2200" in error:
        return "Сократите подпись до 2200 символов."
    if "duplicate" in error:
        return "Это видео уже есть в другой публикации. Проверьте профиль."
    if "previous publication" in error:
        return "Проверьте предыдущую публикацию в этой серии."
    if any(key in error for key in ("token", "permission", "identity", "configuration", "account", "code 190")):
        return "Проверьте подключение аккаунта и права на публикацию в Instagram."
    if state.get("upload_error") == "ProcessingFailedError":
        return "Meta отклонила прямую загрузку. Проверьте настройки передачи через ссылку Content Fabric."
    if any(key in error for key in ("файл", "file", "changed", "копия", "видео", "ffmpeg")):
        return "Проверьте исходное видео и его копию для Instagram в контроле заливки."
    if state.get("status_code") in ("ERROR", "EXPIRED"):
        return "Meta не обработала видео. Проверьте формат и доступность файла."
    return "Проверьте причину отказа в контроле заливки."


def record_failure(job, exc=None, *, review=False):
    if job.platform != "instagram":
        return
    payload = job.payload_json or {}
    state = payload.get("instagram_upload") or {}
    count = int(payload.get("instagram_retries", 0))
    job.scheduled_at = None
    unsafe = (state.get("publish_ambiguous") or state.get("media_id")
              or state.get("status_code") == "PUBLISHED" or job.external_post_id)
    retry = not review and not unsafe and _transient(exc)
    if retry and count < len(DELAYS):
        job.scheduled_at = datetime.now(timezone.utc) + timedelta(minutes=DELAYS[count])
        job.status = PUBLICATION_STATUS_SCHEDULED
        job.payload_json = {**payload, "instagram_retries": count + 1}
        return
    if unsafe:
        job.status = PUBLICATION_STATUS_NEEDS_MANUAL_ACTION
    # Never include raw provider bodies, tokens, signed URLs or local paths.
    reason = _reason(job, state, retry)
    code = re.search(r"HTTP (\d{3})\b", str(job.publish_error or ""))
    if code:
        reason += f" HTTP {code[1]}."
    meta = re.search(r"error code (\d{3,10})\b", str(job.publish_error or ""), re.I)
    if meta:
        reason += f" Код Meta {meta[1]}."
    job.payload_json = {**payload, "instagram_alert": {"status": "pending", "reason": reason}}


def _send(text):
    # The Telegram client logs request URLs (including the bot token) via
    # httpx at INFO in Celery. Keep this notification on the sync HTTP client.
    token = shared_env("TELEGRAM_BOT_TOKEN")
    chat_id = int(shared_env("SCHEDULED_GENERATION_ADMIN_CHAT_ID"))
    if not token:
        raise ValueError("Missing Telegram bot configuration")
    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
        timeout=(5, 15), allow_redirects=False,
    )
    if response.status_code != 200 or response.json().get("ok") is not True:
        raise RuntimeError("Telegram did not confirm delivery")


def deliver_alerts(session_factory, limit):
    with session_factory() as session:
        ids = session.scalars(select(PublicationJob.id).where(
            PublicationJob.platform == "instagram", PublicationJob.status.in_(_TERMINAL),
            PublicationJob.payload_json["instagram_alert"]["status"].as_string() == "pending",
        ).order_by(PublicationJob.updated_at).limit(limit)).all()
    for pk in ids:
        with session_factory() as session:
            job = session.get(PublicationJob, pk, with_for_update={"skip_locked": True})
            if not job or job.status not in _TERMINAL:
                continue
            alert = (job.payload_json or {}).get("instagram_alert") or {}
            if alert.get("status") != "pending":
                continue
            label = "Trial Reels" if job.payload_json.get("instagram_trial") else "Reels"
            title = str(job.title or job.description or "").strip().split("\n")[0][:85]
            text = (f"⚠️ Instagram · {job.project.title} · {job.language.upper()} · {label}\n"
                    f"{title}\n{alert['reason']}\nАвтоповтор остановлен. Задание {job.id}.")
            try:
                _send(text)
            except Exception as exc:
                logger.warning("Instagram operator alert pending for %s (%s)", pk, type(exc).__name__)
                job.updated_at = datetime.now(timezone.utc)
            else:
                job.payload_json = {**job.payload_json, "instagram_alert": {**alert, "status": "sent"}}
            session.commit()
