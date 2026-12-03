from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import requests
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from telethon import functions, types
from telethon.errors import RandomIdDuplicateError

from app import social_publishers as publishers
from app.db import Base
from app.models import Project, PublicationJob


PERMALINK = "https://www.instagram.com/reel/Dxyz123_/"
TARGET = {"title": "for_me", "channel_id": 987, "publisher_id": 456, "access_hash": 654}


@pytest.fixture
def publication(monkeypatch, tmp_path):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(publishers, "SessionLocal", sessions)
    monkeypatch.setattr(publishers, "platform_readiness", lambda *_: SimpleNamespace(ready=True))
    monkeypatch.setattr(publishers, "refresh_zernio_publications", Mock())
    monkeypatch.setattr(requests, "get", Mock(side_effect=AssertionError("Unexpected HTTP request")))
    monkeypatch.setattr(requests, "post", Mock(side_effect=AssertionError("Unexpected HTTP request")))
    media = tmp_path / "reel.mp4"
    media.write_bytes(b"video")

    def create(*, project="grandma_kitchen", platform="instagram", caption="Спасибо @SYNTX_AI!", **fields):
        with sessions() as session:
            job = PublicationJob(
                project=Project(slug=project, title=project), platform=platform, language="ru",
                bundle_key="bundle", status="approved", video_path=str(media), description=caption,
                **fields,
            )
            session.add(job)
            session.commit()
            return job.id

    yield create, sessions
    engine.dispose()


def test_due_worker_notifies_only_after_commit_and_once(publication, monkeypatch):
    from app import instagram_sponsor_notifications as notices

    create, sessions = publication
    job_id = create(payload_json={"external_post_url": PERMALINK})
    publish = Mock(return_value="media-1")
    monkeypatch.setattr(publishers, "_publish_instagram", publish)
    monkeypatch.setattr(notices, "_test_target", lambda: TARGET)

    async def send(target, url, random_id):
        with sessions() as session:
            job = session.get(PublicationJob, job_id)
            assert job.status == "published"
            assert job.external_post_id == "media-1"
        assert target == TARGET
        assert url == PERMALINK
        assert random_id

    delivery = AsyncMock(side_effect=send)
    monkeypatch.setattr(notices, "_send_test_message", delivery)

    assert publishers.publish_due_publication_jobs()[0]["status"] == "published"
    assert publishers.publish_publication_job(job_id)["status"] == "published"
    assert publishers.publish_due_publication_jobs() == []
    publish.assert_called_once()
    delivery.assert_awaited_once()


@pytest.mark.parametrize("project,platform,caption,external_id", [
    ("discipline", "instagram", "@syntx_ai", "media-1"),
    ("grandma_kitchen", "youtube", "@syntx_ai", "media-1"),
    ("grandma_kitchen", "instagram", "@syntx_ai_team", "media-1"),
    ("grandma_kitchen", "instagram", "@syntx_ai.other", "media-1"),
    ("grandma_kitchen", "instagram", "@syntx_ai", None),
])
def test_unqualified_publications_do_not_notify(publication, monkeypatch, project, platform, caption, external_id):
    from app import instagram_sponsor_notifications as notices

    create, sessions = publication
    job_id = create(project=project, platform=platform, caption=caption,
                    payload_json={"external_post_url": PERMALINK})
    monkeypatch.setattr(publishers, "_publish_instagram", Mock(return_value=external_id))
    monkeypatch.setattr(publishers, "_publish_youtube", Mock(return_value=external_id))
    send = AsyncMock()
    monkeypatch.setattr(notices, "_send_test_message", send)

    publishers.publish_due_publication_jobs()

    with sessions() as session:
        assert "instagram_sponsor_notification" not in session.get(PublicationJob, job_id).payload_json
    send.assert_not_awaited()


def test_late_permalink_and_telegram_failure_retry_only_the_notice(publication, monkeypatch):
    from app import instagram_sponsor_notifications as notices

    create, sessions = publication
    job_id = create()
    publish = Mock(return_value="media-1")
    monkeypatch.setattr(publishers, "_publish_instagram", publish)
    lookup = Mock(side_effect=["", PERMALINK])
    monkeypatch.setattr(notices, "_lookup_permalink", lookup)
    monkeypatch.setattr(notices, "_test_target", lambda: TARGET)
    send = AsyncMock(side_effect=[TimeoutError(), None])
    monkeypatch.setattr(notices, "_send_test_message", send)

    publishers.publish_due_publication_jobs()
    send.assert_not_awaited()
    assert publishers.publish_due_publication_jobs() == []
    with sessions() as session:
        job = session.get(PublicationJob, job_id)
        assert job.status == "published"
        assert job.publish_error is None
        assert job.payload_json["external_post_url"] == PERMALINK
        assert job.payload_json["instagram_sponsor_notification"]["status"] == "pending"
    publishers.publish_due_publication_jobs()
    publishers.publish_due_publication_jobs()

    assert lookup.call_count == send.await_count == 2
    assert send.await_args_list[0] == send.await_args_list[1]
    publish.assert_called_once()
    with sessions() as session:
        assert session.get(PublicationJob, job_id).payload_json["instagram_sponsor_notification"]["status"] == "sent"


def test_failed_and_historical_publications_are_not_sent(publication, monkeypatch):
    from app import instagram_sponsor_notifications as notices

    create, sessions = publication
    historical_id = create(payload_json={"external_post_url": PERMALINK})
    with sessions() as session:
        historical = session.get(PublicationJob, historical_id)
        historical.status = "published"
        historical.external_post_id = "old-media"
        failed = PublicationJob(project=historical.project, platform="instagram", language="ru",
                                bundle_key="new-bundle", status="approved", video_path=historical.video_path,
                                description=historical.description)
        session.add(failed)
        session.commit()
        failed_id = failed.id
    monkeypatch.setattr(publishers, "_publish_instagram", Mock(side_effect=publishers.PublicationNeedsReview("unknown")))
    send = AsyncMock()
    monkeypatch.setattr(notices, "_send_test_message", send)

    assert publishers.publish_due_publication_jobs()[0]["status"] == "needs_manual_action"
    assert publishers.publish_publication_job(historical_id)["status"] == "published"
    with sessions() as session:
        for job_id in (historical_id, failed_id):
            assert "instagram_sponsor_notification" not in session.get(PublicationJob, job_id).payload_json
    send.assert_not_awaited()


@pytest.mark.parametrize("author_profiles,personal_sender_available", [(True, True), (True, False), (False, True)])
def test_telegram_sender_is_the_verified_personal_profile(monkeypatch, author_profiles, personal_sender_available):
    import asyncio

    from app import instagram_sponsor_notifications as notices

    async def dispatch(request):
        if isinstance(request, functions.channels.GetSendAsRequest):
            peers = [SimpleNamespace(peer=types.PeerUser(456))] if personal_sender_available else []
            return SimpleNamespace(peers=peers)
        assert isinstance(request, functions.messages.SendMessageRequest)
        assert request.peer.channel_id == 987
        assert isinstance(request.send_as, types.InputPeerSelf)
        assert request.message == f"Здравствуйте, вышел новый ролик, вот ссылка: {PERMALINK}"
        assert request.random_id == 123
        raise RandomIdDuplicateError(request)

    client = AsyncMock(side_effect=dispatch)

    @asynccontextmanager
    async def channel_client(target):
        assert target == TARGET
        channel = SimpleNamespace(title="for_me", channel_id=987, broadcast=True,
                                  signatures=author_profiles, signature_profiles=author_profiles)
        yield client, channel, SimpleNamespace(id=456)

    monkeypatch.setattr(notices.article_publisher, "channel_client", channel_client)

    if author_profiles and personal_sender_available:
        asyncio.run(notices._send_test_message(TARGET, PERMALINK, 123))
        assert client.await_count == 2
    else:
        with pytest.raises(ValueError):
            asyncio.run(notices._send_test_message(TARGET, PERMALINK, 123))
        assert client.await_count == int(author_profiles)
