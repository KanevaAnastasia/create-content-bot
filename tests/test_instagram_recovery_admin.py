from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
import uuid

import pytest
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory

from test_publication_upload_admin import admin_module
from pipeline_admin import tasks
from pipeline_admin.models import Project, PublicationJob


@pytest.fixture
def recovery_admin(monkeypatch, tmp_path):
    video = tmp_path / "approved.mp4"
    video.write_bytes(b"approved")
    job = PublicationJob(
        id=uuid.uuid4(), project=Project(id=uuid.uuid4(), slug="discipline"),
        bundle_key="bundle", platform="instagram", language="ru", status="failed",
        video_path=str(video), title="Approved title", description="Approved caption",
        payload_json={"instagram_upload": {"stage": "upload_rejected", "account_id": "account"}},
    )
    job.save = Mock()
    model_admin = admin_module.PublicationJobAdmin(PublicationJob, admin_module.admin.site)
    monkeypatch.setattr(model_admin, "get_object", lambda *_: job)
    monkeypatch.setattr(model_admin, "has_change_permission", lambda *_: True)
    monkeypatch.setattr(model_admin.admin_site, "each_context", lambda *_: {})
    monkeypatch.setattr(model_admin, "message_user", Mock())
    manager = Mock()
    manager.select_for_update.return_value.get.return_value = job
    monkeypatch.setattr(PublicationJob, "objects", manager)
    monkeypatch.setattr(admin_module.transaction, "atomic", nullcontext)
    dispatch = Mock()
    monkeypatch.setattr(tasks, "dispatch_publication_jobs", dispatch)

    def request(method="post", data=None):
        req = getattr(RequestFactory(), method)("/recovery/", data or {})
        req.user = SimpleNamespace(pk="operator")
        return req

    return model_admin, job, manager, dispatch, request


def test_recovery_get_previews_exact_scope_without_dispatch(recovery_admin):
    model_admin, job, _, dispatch, request = recovery_admin
    response = model_admin.instagram_recovery_view(request("get"), job.pk)
    html = response.render().content.decode()
    for expected in ("discipline", "account", "RU", "Approved caption", "tmpfiles.org", "через час"):
        assert expected in html
    dispatch.assert_not_called()
    job.save.assert_not_called()


def test_recovery_post_pins_consent_preserves_container_and_dispatches_only_selected_job(recovery_admin):
    model_admin, job, _, dispatch, request = recovery_admin
    response = model_admin.instagram_recovery_view(request(data={"confirm": "tmpfiles"}), job.pk)
    assert response.status_code == 302
    assert job.status == "approved"
    assert job.payload_json["instagram_upload"]["account_id"] == "account"
    consent = job.payload_json["instagram_url_recovery"]
    assert consent["requested_by"] == "operator"
    assert consent["scope"]["job_id"] == str(job.id)
    assert consent["scope"]["project_id"] == str(job.project_id)
    dispatch.assert_called_once_with([str(job.id)])
    model_admin.instagram_recovery_view(request(data={"confirm": "tmpfiles"}), job.pk)
    assert dispatch.call_count == 1


def test_recovery_requires_change_permission(recovery_admin, monkeypatch):
    model_admin, job, _, dispatch, request = recovery_admin
    monkeypatch.setattr(model_admin, "has_change_permission", lambda *_: False)
    with pytest.raises(PermissionDenied):
        model_admin.instagram_recovery_view(request(data={"confirm": "tmpfiles"}), job.pk)
    dispatch.assert_not_called()


@pytest.mark.parametrize("blocked", ["published", "publishing", "approved", "ambiguous"])
def test_stale_recovery_page_cannot_override_new_state(recovery_admin, blocked):
    model_admin, job, manager, dispatch, request = recovery_admin
    locked = SimpleNamespace(**job.__dict__)
    if blocked == "ambiguous":
        locked.payload_json = {"instagram_upload": {"stage": "upload_rejected", "publish_ambiguous": True}}
    else:
        locked.status = blocked
    manager.select_for_update.return_value.get.return_value = locked
    model_admin.instagram_recovery_view(request(data={"confirm": "tmpfiles"}), job.pk)
    dispatch.assert_not_called()
    job.save.assert_not_called()


def test_queue_failure_restores_only_unchanged_request(recovery_admin):
    model_admin, job, manager, dispatch, request = recovery_admin
    old_payload = job.payload_json
    dispatch.side_effect = RuntimeError("queue unavailable")
    model_admin.instagram_recovery_view(request(data={"confirm": "tmpfiles"}), job.pk)
    assert job.status == "failed"
    assert job.payload_json == old_payload
    assert manager.select_for_update.call_count == 2
    assert job.save.call_count == 2


def test_queue_error_cannot_revert_job_already_claimed_by_worker(recovery_admin):
    model_admin, job, _, dispatch, request = recovery_admin

    def dispatch_then_fail(*_):
        job.status = "publishing"
        raise RuntimeError("queue acknowledgement lost")

    dispatch.side_effect = dispatch_then_fail
    model_admin.instagram_recovery_view(request(data={"confirm": "tmpfiles"}), job.pk)
    assert job.status == "publishing"
    assert job.payload_json["instagram_url_recovery"]["provider"] == "tmpfiles"
    assert job.save.call_count == 1


def test_plain_post_does_not_authorize_hosting(recovery_admin):
    model_admin, job, _, dispatch, request = recovery_admin
    response = model_admin.instagram_recovery_view(request(), job.pk)
    assert response.status_code == 200
    dispatch.assert_not_called()


@pytest.mark.parametrize("data,reduced", [({}, False), ({"quality": "lower_1080"}, True)])
def test_retry_quality_changes_only_on_explicit_button(recovery_admin, data, reduced):
    model_admin, job, _, dispatch, request = recovery_admin
    response = model_admin.retry_publication_job_view(request(data=data), job.pk)
    assert response.status_code == 302
    assert bool(job.payload_json.get("lower_quality_1080")) == reduced
    assert job.payload_json["instagram_upload"]["stage"] == "upload_rejected"
    dispatch.assert_called_once_with([str(job.pk)])


def test_lower_quality_cannot_replace_submitted_tiktok(recovery_admin):
    model_admin, job, _, dispatch, request = recovery_admin
    job.platform = "tiktok"
    job.payload_json = {"zernio_request": {"publishNow": True}}
    model_admin.retry_publication_job_view(request(data={"quality": "lower_1080"}), job.pk)
    dispatch.assert_not_called()
    job.save.assert_not_called()


def test_large_retry_reconfirms_host_before_dispatch(recovery_admin, monkeypatch, tmp_path):
    model_admin, job, _, dispatch, request = recovery_admin
    monkeypatch.setattr("app.instagram_recovery.shared_env", lambda name: "https://media.example.com")
    job.payload_json["instagram_url_recovery"] = {"provider": "tmpfiles"}
    with (tmp_path / "approved.mp4").open("wb") as file:
        file.truncate(108_817_123)
    retry = model_admin.retry_publication_job_view(request(), job.pk)
    assert retry.url.endswith(f"/{job.pk}/instagram-recovery/")
    preview = model_admin.instagram_recovery_view(request(data={"confirm": "tmpfiles"}), job.pk)
    html = preview.render().content.decode()
    assert "без дополнительного сжатия" in html and "tmpfiles.org" not in html
    assert 'value="content_fabric"' in html
    dispatch.assert_not_called()
    model_admin.instagram_recovery_view(request(data={"confirm": "content_fabric"}), job.pk)
    dispatch.assert_called_once_with([str(job.pk)])
    assert job.payload_json["instagram_url_recovery"]["provider"] == "content_fabric"
    assert not job.payload_json.get("lower_quality_1080")


def test_signed_recovery_serves_only_current_delivery_copy(recovery_admin, monkeypatch, tmp_path):
    from django.http import Http404
    from app import instagram_recovery as recovery
    from pipeline_admin.views import publication_media_view

    _, job, manager, _, _ = recovery_admin
    delivery = tmp_path / "approved.reduced1080.mp4"
    job.payload_json["lower_quality_1080"] = True
    delivery.write_bytes(b"approved delivery copy")
    monkeypatch.setattr(recovery, "TMPFILES_LIMIT", 10)
    monkeypatch.setattr(recovery, "shared_env", lambda name: "https://media.example.com")
    monkeypatch.setattr(recovery, "_signing_key", lambda: b"test-secret")
    job.payload_json["instagram_url_recovery"] = recovery.instagram_recovery_request(job, "admin")
    job.status = "publishing"
    manager.filter.return_value.first.return_value = job
    response = Mock(status_code=200)
    response.iter_content.return_value = [delivery.read_bytes()]
    get = Mock(return_value=nullcontext(response))
    monkeypatch.setattr(recovery.requests, "get", get)
    url = recovery.signed_instagram_video(job, delivery)
    assert url.startswith(f"https://media.example.com/publication-media/{job.pk}/ig.")
    assert get.call_args.kwargs["allow_redirects"] is False
    token = url.split("/")[-2]

    def serve(value=token, **headers):
        return publication_media_view(RequestFactory().get("/", **headers), job.pk, value)

    result = serve()
    assert result["Cache-Control"] == "private, no-store"
    assert b"".join(result.streaming_content) == delivery.read_bytes()
    result.close()
    partial = serve(HTTP_RANGE="bytes=2-5")
    assert partial.status_code == 206
    assert b"".join(partial.streaming_content) == delivery.read_bytes()[2:6]
    with pytest.raises(Http404):
        serve(token[:-1] + ("0" if token[-1] != "0" else "1"))
    for field, value in (("id", uuid.uuid4()), ("attempt_count", 5), ("status", "published"),
                         ("platform", "vk"), ("description", "other caption")):
        old = getattr(job, field)
        setattr(job, field, value)
        with pytest.raises(Http404):
            serve()
        setattr(job, field, old)
    with monkeypatch.context() as context:
        context.setattr(recovery.time, "time", lambda: int(token.split(".")[1]) + 1)
        with pytest.raises(Http404):
            serve()
    delivery.write_bytes(b"different bytes")
    with pytest.raises(Http404):
        serve()
    with pytest.raises(ValueError, match="does not match"):
        recovery.signed_instagram_video(job, delivery)


def test_original_requires_explicit_choice_and_verified_hash(recovery_admin, monkeypatch):
    import hashlib
    from pathlib import Path
    from app import instagram_recovery as recovery

    model_admin, job, _, dispatch, request = recovery_admin
    monkeypatch.setattr(recovery, "shared_env", lambda name: "https://media.example.com")
    monkeypatch.setattr(recovery, "_signing_key", lambda: b"test-secret")
    model_admin.instagram_recovery_view(request(data={"confirm": "original"}), job.pk)
    dispatch.assert_not_called()
    source = Path(job.video_path)
    job.payload_json["video_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    job.payload_json["lower_quality_1080"] = True
    model_admin.instagram_recovery_view(request(data={"confirm": "original"}), job.pk)
    dispatch.assert_called_once_with([str(job.pk)])
    assert job.payload_json["instagram_url_recovery"]["original"] is True
    assert job.payload_json["lower_quality_1080"] is False
    job.status = "publishing"
    check = Mock()
    monkeypatch.setattr(recovery, "_verify_download", check)
    url = recovery.signed_instagram_video(job, source)
    assert recovery.instagram_recovery_file(job, url.split("/")[-2]) == source
    job.payload_json["video_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="Оригинал отличается"):
        recovery.signed_instagram_video(job, source)
    check.assert_called_once()


def test_youtube_quality_button_is_locked_after_session_starts(recovery_admin):
    model_admin, job, _, dispatch, request = recovery_admin
    job.platform = "youtube"
    job.payload_json = {"youtube_upload": {"stage": "uploading"}}
    model_admin.retry_publication_job_view(request(data={"quality": "lower_1080"}), job.pk)
    dispatch.assert_not_called()
    job.payload_json = {}
    model_admin.retry_publication_job_view(request(data={"quality": "lower_1080"}), job.pk)
    dispatch.assert_called_once_with([str(job.pk)])
    assert job.payload_json["lower_quality_1080"] is True
