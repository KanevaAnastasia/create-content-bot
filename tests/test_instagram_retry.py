import hashlib
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import instagram_delivery as delivery, instagram_retry as retry, social_publishers as pub
from app.db import Base
from app.models import Project, PublicationJob


@pytest.fixture
def queue(monkeypatch, tmp_path):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(pub, "SessionLocal", factory)
    monkeypatch.setattr(pub, "platform_readiness", lambda *_: SimpleNamespace(ready=True))
    monkeypatch.setattr(pub, "refresh_zernio_publications", Mock())
    send = Mock()
    monkeypatch.setattr(retry, "_send", send)
    publish = Mock()
    monkeypatch.setattr(pub, "_publish_instagram", publish)
    path = tmp_path / "source.mp4"
    path.write_bytes(b"approved")
    with factory() as session:
        job = PublicationJob(project=Project(slug="discipline", title="Дисциплина"),
                             platform="instagram", language="en", status="approved",
                             bundle_key="b", video_path=str(path), description="Atelier", payload_json={})
        session.add(job)
        session.commit()
    yield factory, job.id, publish, send
    engine.dispose()


def test_exponential_backoff_survives_queue_scans_and_stops(queue):
    factory, pk, publish, send = queue
    publish.side_effect = requests.Timeout("private-url")
    for count, minutes in enumerate((2, 4, 8, 16, 32), 1):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        assert pub.publish_due_publication_jobs()[0]["status"] == "scheduled"
        assert pub.publish_due_publication_jobs() == []
        assert pub.publish_publication_job(pk)["status"] == "scheduled"
        with factory() as session:
            j = session.get(PublicationJob, pk)
            assert j.payload_json["instagram_retries"] == count
            assert abs((j.scheduled_at - now).total_seconds() - 60 * minutes) < 3
            j.scheduled_at = now - timedelta(seconds=1)
            session.commit()
    assert pub.publish_due_publication_jobs()[0]["status"] == "failed"
    assert pub.publish_publication_job(pk)["status"] == "failed"
    assert publish.call_count == 6
    assert pub.publish_due_publication_jobs() == []
    send.assert_called_once()
    assert "пять" in send.call_args.args[0]
    assert "private-url" not in send.call_args.args[0]


def test_alert_retries_independently_and_stops_after_success(queue):
    factory, pk, publish, send = queue
    publish.side_effect = pub.PublicationDeliveryError("Instagram caption exceeds 2200 characters. secret-url")
    send.side_effect = [TimeoutError(), None]
    assert pub.publish_publication_job(pk)["status"] == "failed"
    for _ in range(3):
        assert pub.publish_due_publication_jobs() == []
    assert send.call_count == 2
    text = send.call_args.args[0]
    assert all(value in text for value in ("Дисциплина", "EN", "2200", "Atelier"))
    assert "secret-url" not in text
    publish.assert_called_once()
    with factory() as session:
        assert session.get(PublicationJob, pk).payload_json["instagram_alert"]["status"] == "sent"


@pytest.mark.parametrize("error", [
    requests.Timeout(),
    pub.PublicationDeliveryError("Instagram container failed: Error: Media upload has failed with error code 2207053."),
])
def test_ambiguous_never_retries(queue, error):
    factory, pk, publish, send = queue
    with factory() as session:
        j = session.get(PublicationJob, pk)
        j.payload_json = {"instagram_upload": {"publish_ambiguous": True}}
        session.commit()
    publish.side_effect = error
    assert pub.publish_publication_job(pk)["status"] == "needs_manual_action"
    pub.publish_due_publication_jobs()
    assert "дубль" in send.call_args.args[0]
    publish.assert_called_once()


def test_scheduled_retry_succeeds_without_alert(queue):
    factory, pk, publish, send = queue
    publish.side_effect = [ValueError("Temporary media verification timed out"), "meta-id"]
    assert pub.publish_publication_job(pk)["status"] == "scheduled"
    with factory() as session:
        j = session.get(PublicationJob, pk)
        j.scheduled_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()
    assert pub.publish_due_publication_jobs()[0]["external_post_id"] == "meta-id"
    assert pub.publish_due_publication_jobs() == []
    send.assert_not_called()


@pytest.mark.parametrize("http,body,temporary", [
    (400, {"code": 190}, False), (400, {"is_transient": True}, True),
    (400, {"error_subcode": 2207053}, True), (400, {"error_subcode": 2207085}, True),
    (429, {}, True), (503, {}, True),
])
def test_meta_response_classification(http, body, temporary):
    response = Mock(status_code=http, ok=False)
    response.json.return_value = {"error": body}
    with pytest.raises(pub.PublicationDeliveryError) as err:
        pub._response_json(response, "Instagram container status")
    assert isinstance(err.value, retry.TemporaryFailure) == temporary


def test_threshold_does_not_encode(tmp_path, monkeypatch):
    monkeypatch.setattr(delivery, "LIMIT", 4)
    source = tmp_path / "video.mp4"
    source.write_bytes(b"1234")
    assert delivery.prepare_delivery(None, source) == source


@pytest.mark.parametrize("padding", [True, False])
def test_size_copy_real_ffmpeg(tmp_path, monkeypatch, padding):
    from app.post_production import _resolve_ffmpeg, _video_dimensions
    from app.instagram_recovery import _delivery_path
    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        pytest.skip("ffmpeg unavailable")
    source = tmp_path / "source.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=480x854:rate=24",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "1.5",
                    "-c:v", "libx264", "-threads", "2", "-crf", "12", "-c:a", "aac", str(source)], check=True)
    limit = source.stat().st_size + 1000 if padding else source.stat().st_size // 2
    if padding:
        with source.open("ab") as stream:
            stream.write((4096).to_bytes(4, "big") + b"free" + bytes(4088))
    monkeypatch.setattr(delivery, "LIMIT", limit)
    master = source.read_bytes()
    job = SimpleNamespace(id=uuid.uuid4(), video_path=str(source),
                          payload_json={"video_sha256": hashlib.sha256(master).hexdigest()})
    target = delivery.prepare_delivery(job, source)
    assert job.payload_json["instagram_copy"]["mode"] == ("remux" if padding else "two_pass")
    assert source.read_bytes() == master
    assert target == _delivery_path(job)
    assert target.stat().st_size <= limit
    assert _video_dimensions(target) == (480, 854)
    def audio(path):
        return subprocess.check_output([ffmpeg, "-v", "error", "-i", str(path),
                                        "-vn", "-c:a", "copy", "-f", "adts", "-"])
    assert audio(target) == audio(source)
    mtime = target.stat().st_mtime_ns
    assert delivery.prepare_delivery(job, source).stat().st_mtime_ns == mtime


@pytest.mark.parametrize("code", [2207077, 2207052, 2207053])
def test_meta_upload_error_is_rescheduled(queue, code):
    factory, pk, publish, send = queue
    error = f"Instagram container failed: Error: Media upload has failed with error code {code}."
    with factory() as session:
        j = session.get(PublicationJob, pk)
        j.status = "scheduled"
        j.scheduled_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        j.payload_json = {"instagram_retries": 1, "instagram_upload": {"status_code": "ERROR"}}
        session.commit()
    publish.side_effect = pub.PublicationDeliveryError(error)
    assert pub.publish_publication_job(pk)["status"] == "scheduled"
    with factory() as session:
        j = session.get(PublicationJob, pk)
        assert j.payload_json["instagram_retries"] == 2
        assert "instagram_alert" not in j.payload_json
    send.assert_not_called()


def test_alert_requires_telegram_confirmation(monkeypatch):
    monkeypatch.setattr(retry, "shared_env", lambda name: "123" if "CHAT_ID" in name else "fake")
    response = Mock(status_code=200)
    response.json.side_effect = [{"ok": False}, {"ok": True}]
    post = Mock(return_value=response)
    monkeypatch.setattr(requests, "post", post)
    with pytest.raises(RuntimeError):
        retry._send("message")
    retry._send("message")
    assert post.call_args.kwargs["json"]["chat_id"] == 123
    assert post.call_args.kwargs["allow_redirects"] is False
