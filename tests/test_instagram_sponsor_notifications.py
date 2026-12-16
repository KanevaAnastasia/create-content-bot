from contextlib import asynccontextmanager
from datetime import datetime, timezone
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
TARGET = "@ruslan_syntxai"
ORIGINAL = "Здравствуйте, вышел новый ролик, вот ссылка:"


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

    async def send(target, message, random_id):
        with sessions() as session:
            job = session.get(PublicationJob, job_id)
            assert job.status == "published"
            assert job.external_post_id == "media-1"
        assert target == TARGET
        assert message == f"{job.payload_json['instagram_sponsor_notification']['phrase']} {PERMALINK}"
        assert random_id

    delivery = AsyncMock(side_effect=send)
    monkeypatch.setattr(notices, "_send_message", delivery)

    assert publishers.publish_due_publication_jobs()[0]["status"] == "published"
    assert publishers.publish_publication_job(job_id)["status"] == "published"
    assert publishers.publish_due_publication_jobs() == []
    publish.assert_called_once()
    delivery.assert_awaited_once()


@pytest.mark.parametrize("index", range(4))
def test_each_phrase_can_be_sent(publication, monkeypatch, index):
    from app import instagram_sponsor_notifications as notices

    assert len(set(notices.PHRASES)) == len(notices.PHRASES) == 4
    assert all("ещё" not in phrase for phrase in notices.PHRASES)
    assert "Руслан" not in notices.PHRASES[index]
    assert ORIGINAL in notices.PHRASES
    create, _ = publication
    create(payload_json={"external_post_url": PERMALINK})
    monkeypatch.setattr(publishers, "_publish_instagram", Mock(return_value="media-1"))
    monkeypatch.setattr(notices, "choice", lambda options: options[index])
    send = AsyncMock()
    monkeypatch.setattr(notices, "_send_message", send)
    publishers.publish_due_publication_jobs()
    assert send.await_args.args[:2] == (TARGET, f"{notices.PHRASES[index]} {PERMALINK}")


@pytest.mark.parametrize("hour,previous_target,expected", [
    (21, TARGET, "Добрый день! Вот ещё новый ролик:"),
    (20, TARGET, ORIGINAL),
    (21, "for_me", ORIGINAL),
])
def test_second_reel_uses_moscow_publication_day(publication, monkeypatch, hour, previous_target, expected):
    from app import instagram_sponsor_notifications as notices

    create, sessions = publication
    job_id = create(payload_json={"external_post_url": PERMALINK})
    choose = Mock(return_value=ORIGINAL)
    monkeypatch.setattr(notices, "choice", choose)
    with sessions() as session:
        job = session.get(PublicationJob, job_id)
        previous = PublicationJob(
            project=job.project, platform="instagram", language="ru", bundle_key="older",
            video_path=job.video_path, status="published", external_post_id="older-media",
            published_at=datetime(2026, 12, 15, hour, 59, tzinfo=timezone.utc),
            payload_json={"instagram_sponsor_notification": {"target": previous_target, "status": "sent"}},
        )
        session.add(previous)
        session.commit()
        job.status = "published"
        job.external_post_id = "new-media"
        job.published_at = datetime(2026, 12, 16, 8, tzinfo=timezone.utc)
        notices.queue_notification(job, session)
        session.commit()

    send = AsyncMock()
    monkeypatch.setattr(notices, "_send_message", send)
    publishers.publish_due_publication_jobs()
    assert send.await_args.args[:2] == (TARGET, f"{expected} {PERMALINK}")
    assert choose.call_count == int(expected == ORIGINAL)


def test_pending_before_phrase_selection_uses_original(publication, monkeypatch):
    from app import instagram_sponsor_notifications as notices

    create, sessions = publication
    state = {"status": "pending", "target": TARGET}
    job_id = create(payload_json={"external_post_url": PERMALINK, "instagram_sponsor_notification": state})
    with sessions() as session:
        session.get(PublicationJob, job_id).status = "published"
        session.commit()
    send = AsyncMock()
    monkeypatch.setattr(notices, "_send_message", send)
    publishers.publish_due_publication_jobs()
    assert send.await_args.args[:2] == (TARGET, f"{ORIGINAL} {PERMALINK}")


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
    monkeypatch.setattr(notices, "_send_message", send)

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
    choose = Mock(return_value="Здравствуйте! Делюсь ссылкой на новое видео:")
    monkeypatch.setattr(notices, "choice", choose)
    monkeypatch.setattr(notices, "_lookup_permalink", lookup)
    send = AsyncMock(side_effect=[TimeoutError(), None])
    monkeypatch.setattr(notices, "_send_message", send)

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
    choose.assert_called_once()
    assert send.await_args.args[1] == f"{choose.return_value} {PERMALINK}"
    assert send.await_args_list[0] == send.await_args_list[1]
    publish.assert_called_once()
    with sessions() as session:
        state = session.get(PublicationJob, job_id).payload_json["instagram_sponsor_notification"]
        assert state["status"] == "sent"
        assert state["target"] == TARGET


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
    monkeypatch.setattr(notices, "_send_message", send)

    assert publishers.publish_due_publication_jobs()[0]["status"] == "needs_manual_action"
    assert publishers.publish_publication_job(historical_id)["status"] == "published"
    with sessions() as session:
        for job_id in (historical_id, failed_id):
            assert "instagram_sponsor_notification" not in session.get(PublicationJob, job_id).payload_json
    send.assert_not_awaited()


def test_old_test_channel_notifications_do_not_reach_the_new_recipient(publication, monkeypatch):
    from app import instagram_sponsor_notifications as notices

    create, sessions = publication
    old_state = {"status": "pending", "target": "for_me"}
    job_id = create(payload_json={"external_post_url": PERMALINK, "instagram_sponsor_notification": old_state})
    with sessions() as session:
        job = session.get(PublicationJob, job_id)
        job.status = "published"
        job.external_post_id = "test-media"
        session.commit()
    send = AsyncMock()
    monkeypatch.setattr(notices, "_send_message", send)

    assert publishers.publish_due_publication_jobs() == []

    send.assert_not_awaited()
    with sessions() as session:
        assert session.get(PublicationJob, job_id).payload_json["instagram_sponsor_notification"] == old_state


@pytest.mark.parametrize("recipient", [
    types.User(id=987, access_hash=654, username="ruslan_syntxai"),
    types.User(id=987, access_hash=654, bot=True),
    types.User(id=456, access_hash=654),
    types.PeerChannel(987),
])
def test_telegram_sends_a_private_message_from_the_verified_owner(monkeypatch, recipient):
    import asyncio

    from app import instagram_sponsor_notifications as notices

    async def dispatch(request):
        assert isinstance(request, functions.messages.SendMessageRequest)
        assert isinstance(request.peer, types.InputPeerUser)
        assert request.peer.user_id == 987
        assert request.send_as is None
        assert request.message == f"Здравствуйте, вышел новый ролик, вот ссылка: {PERMALINK}"
        assert request.random_id == 123
        raise RandomIdDuplicateError(request)

    client = AsyncMock(side_effect=dispatch)
    client.get_entity = AsyncMock(return_value=recipient)

    @asynccontextmanager
    async def owner_client(publisher_id):
        assert publisher_id == 456
        yield client, SimpleNamespace(id=456)

    monkeypatch.setattr(notices.article_store, "snapshot", lambda: {"publisher_id": 456})
    monkeypatch.setattr(notices.article_publisher, "owner_client", owner_client)

    if getattr(recipient, "username", None) == "ruslan_syntxai":
        asyncio.run(notices._send_message(TARGET, f"{ORIGINAL} {PERMALINK}", 123))
        client.assert_awaited_once()
    else:
        with pytest.raises(ValueError):
            asyncio.run(notices._send_message(TARGET, f"{ORIGINAL} {PERMALINK}", 123))
        client.assert_not_awaited()
    client.get_entity.assert_awaited_once_with(TARGET)
