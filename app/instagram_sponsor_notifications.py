"""Send the owner's Telegram notice for a newly published sponsored Reel."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone

from sqlalchemy import select

from . import article_publisher, article_store
from .models import PublicationJob
from .publications import GRANDMA_PROJECT_SLUG, PUBLICATION_STATUS_PUBLISHED, SYNTX_INSTAGRAM_MENTION


_STATE = "instagram_sponsor_notification"
_TEST_CHANNEL = "for_me"
_PERMALINK = re.compile(r"https://(?:www\.)?instagram\.com/(?:reel|reels|p)/[A-Za-z0-9_-]+/?")
logger = logging.getLogger(__name__)


def queue_notification(job: PublicationJob) -> None:
    """Record intent in the same commit that records Instagram success."""
    if (job.platform == "instagram" and job.project.slug == GRANDMA_PROJECT_SLUG
            and job.external_post_id and SYNTX_INSTAGRAM_MENTION.search(job.description or "")):
        job.payload_json = {**(job.payload_json or {}), _STATE: {"status": "pending", "target": _TEST_CHANNEL}}


def _test_target() -> dict:
    target = json.loads((article_store.ROOT / "test_target.json").read_text(encoding="utf-8"))
    if (target.get("title") != _TEST_CHANNEL or not target.get("publisher_id")
            or not target.get("channel_id") or not (target.get("username") or target.get("access_hash"))):
        raise ValueError("Missing verified for_me channel or owner account")
    return target


async def _send_test_message(target: dict, url: str, random_id: int) -> None:
    from telethon import functions, types
    from telethon.errors import RandomIdDuplicateError

    async with article_publisher.channel_client(target) as (client, channel, me):
        if channel.title != _TEST_CHANNEL:
            raise ValueError("The Telegram test channel title changed")
        if channel.broadcast and not (channel.signatures and channel.signature_profiles):
            raise ValueError("Author profiles are disabled in for_me")
        peers = await client(functions.channels.GetSendAsRequest(channel))
        if not any(isinstance(item.peer, types.PeerUser) and item.peer.user_id == me.id for item in peers.peers):
            raise ValueError("Personal sender is unavailable in for_me")
        try:
            await client(functions.messages.SendMessageRequest(
                peer=channel,
                send_as=types.InputPeerSelf(),
                message=f"Здравствуйте, вышел новый ролик, вот ссылка: {url}",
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
    target = _test_target()
    if state["target"] != target["title"]:
        raise ValueError("The saved notification target changed")
    random_id = int.from_bytes(job.id.bytes[:8], byteorder="big", signed=True)
    asyncio.run(asyncio.wait_for(_send_test_message(target, url, random_id), timeout=20))


def deliver_pending_notifications(session_factory, *, limit: int) -> None:
    with session_factory() as session:
        ids = session.scalars(select(PublicationJob.id).where(
            PublicationJob.platform == "instagram",
            PublicationJob.status == PUBLICATION_STATUS_PUBLISHED,
            PublicationJob.payload_json[_STATE]["status"].as_string() == "pending",
        ).order_by(PublicationJob.updated_at, PublicationJob.id).limit(limit)).all()

    for job_id in ids:
        with session_factory() as session:
            job = session.get(PublicationJob, job_id, with_for_update={"skip_locked": True})
            if job is None or job.status != PUBLICATION_STATUS_PUBLISHED:
                continue
            state = (job.payload_json or {}).get(_STATE, {})
            if state.get("status") != "pending":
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
                    "sent_at": datetime.now(timezone.utc).isoformat(),
                }
            job.payload_json = {**job.payload_json, _STATE: state}
            session.commit()
