"""Send the owner's Telegram notice for a newly published sponsored Reel."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from random import choice
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import article_publisher, article_store
from .models import Project, PublicationJob
from .publications import GRANDMA_PROJECT_SLUG, PUBLICATION_STATUS_PUBLISHED, SYNTX_INSTAGRAM_MENTION


_STATE = "instagram_sponsor_notification"
_RECIPIENT = "@ruslan_syntxai"
_MOSCOW = ZoneInfo("Europe/Moscow")
_ORIGINAL_PHRASE = "Здравствуйте, вышел новый ролик, вот ссылка:"
_FOLLOWUP_PHRASE = "Добрый день! Вот ещё новый ролик:"
PHRASES = (
    _ORIGINAL_PHRASE,
    "Здравствуйте! Делюсь ссылкой на новое видео:",
    "Руслан, добрый день! Опубликовала новый ролик:",
    "Здравствуйте, Руслан! Новый ролик уже в Instagram:",
)
_PERMALINK = re.compile(r"https://(?:www\.)?instagram\.com/(?:reel|reels|p)/[A-Za-z0-9_-]+/?")
logger = logging.getLogger(__name__)


def _choose_phrase(job: PublicationJob, session: Session) -> str:
    # Serialize simultaneous publications until their notification choices are committed.
    session.scalar(select(Project.id).where(Project.id == job.project_id).with_for_update())
    start = job.published_at.astimezone(_MOSCOW).replace(hour=0, minute=0, second=0, microsecond=0)
    previous = session.scalar(select(PublicationJob.id).where(
        PublicationJob.project_id == job.project_id,
        PublicationJob.platform == "instagram",
        PublicationJob.status == PUBLICATION_STATUS_PUBLISHED,
        PublicationJob.id != job.id,
        PublicationJob.published_at >= start.astimezone(timezone.utc),
        PublicationJob.published_at < (start + timedelta(days=1)).astimezone(timezone.utc),
        PublicationJob.payload_json[_STATE]["target"].as_string() == _RECIPIENT,
    ).limit(1))
    return _FOLLOWUP_PHRASE if previous else choice(PHRASES)


def queue_notification(job: PublicationJob, session: Session) -> None:
    """Record intent in the same commit that records Instagram success."""
    if (job.platform == "instagram" and job.project.slug == GRANDMA_PROJECT_SLUG
            and job.external_post_id and SYNTX_INSTAGRAM_MENTION.search(job.description or "")):
        state = {"status": "pending", "target": _RECIPIENT, "phrase": _choose_phrase(job, session)}
        job.payload_json = {**(job.payload_json or {}), _STATE: state}


async def _send_message(target: str, message: str, random_id: int) -> None:
    from telethon import functions, types, utils
    from telethon.errors import RandomIdDuplicateError

    publisher_id = article_store.snapshot().get("publisher_id")
    if not publisher_id:
        raise ValueError("Missing verified Telegram publisher account")
    async with article_publisher.owner_client(publisher_id) as (client, me):
        recipient = await client.get_entity(target)
        if not isinstance(recipient, types.User) or recipient.bot or recipient.deleted or recipient.id == me.id:
            raise ValueError("The Instagram notification recipient must be another personal Telegram account")
        try:
            await client(functions.messages.SendMessageRequest(
                peer=utils.get_input_peer(recipient),
                message=message,
                random_id=random_id,
            ))
        except RandomIdDuplicateError:
            # Telegram already accepted this same message before we recorded success.
            pass


def _lookup_permalink(job: PublicationJob) -> str:
    from .social_publishers import _instagram_access_token, _instagram_media_permalink

    token = _instagram_access_token(job.project.slug, job.language)
    return _instagram_media_permalink(job.external_post_id, token)


def _deliver(job: PublicationJob, state: dict) -> None:
    url = str((job.payload_json or {}).get("external_post_url") or "")
    if not _PERMALINK.fullmatch(url):
        url = _lookup_permalink(job)
        if not _PERMALINK.fullmatch(url):
            raise ValueError("Instagram permalink is unavailable")
        job.payload_json = {**job.payload_json, "external_post_url": url}
    random_id = int.from_bytes(job.id.bytes[:8], byteorder="big", signed=True)
    phrase = state.get("phrase") or _ORIGINAL_PHRASE
    asyncio.run(asyncio.wait_for(_send_message(state["target"], f"{phrase} {url}", random_id), timeout=20))


def deliver_pending_notifications(session_factory, *, limit: int) -> None:
    with session_factory() as session:
        ids = session.scalars(select(PublicationJob.id).where(
            PublicationJob.platform == "instagram",
            PublicationJob.status == PUBLICATION_STATUS_PUBLISHED,
            PublicationJob.payload_json[_STATE]["status"].as_string() == "pending",
            PublicationJob.payload_json[_STATE]["target"].as_string() == _RECIPIENT,
        ).order_by(PublicationJob.updated_at, PublicationJob.id).limit(limit)).all()

    for job_id in ids:
        with session_factory() as session:
            job = session.get(PublicationJob, job_id, with_for_update={"skip_locked": True})
            if job is None or job.status != PUBLICATION_STATUS_PUBLISHED:
                continue
            state = (job.payload_json or {}).get(_STATE, {})
            if state.get("status") != "pending" or state.get("target") != _RECIPIENT:
                continue
            try:
                _deliver(job, state)
            except Exception as exc:
                error = type(exc).__name__
                logger.warning("Instagram sponsor notice pending for %s (%s)", job_id, error)
                state = {**state, "last_error": error}
                job.updated_at = datetime.now(timezone.utc)
            else:
                state = {
                    "status": "sent",
                    "target": state["target"],
                    "phrase": state.get("phrase") or _ORIGINAL_PHRASE,
                    "sent_at": datetime.now(timezone.utc).isoformat(),
                }
            job.payload_json = {**job.payload_json, _STATE: state}
            session.commit()
