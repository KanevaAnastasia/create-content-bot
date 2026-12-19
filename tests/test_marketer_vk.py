import pytest
from app import marketer as m
from app import marketer_vk as vk


def test_vk_metrics_are_video_only(monkeypatch):
    monkeypatch.setattr(vk, "project_env", lambda *a: "123")
    monkeypatch.setattr(vk, "read_vk", lambda *a, **kw: {"items": [{
        "owner_id": -123, "id": 45, "views": 0, "comments": 2,
        "likes": {"count": 3}, "reposts": {"count": 1}}]})
    result = m.collect_metrics({"platform": "vk", "project_slug": "test", "external_post_id": "-123_45"}, "token")
    assert result["metrics"] == {"views": 0, "reach": None, "likes": 3, "comments": 2, "saves": None, "shares": 1}


def test_vk_wrong_project_is_rejected_before_request(monkeypatch):
    monkeypatch.setattr(vk, "project_env", lambda *a: "123")
    monkeypatch.setattr(vk, "read_vk", lambda *a, **kw: pytest.fail("Must not query wrong owner"))
    with pytest.raises(m.MetricsUnavailable):
        vk.video_metrics({"project_slug": "test", "external_post_id": "-999_45"}, "token")


def test_vk_comment_sample_preserves_reply_author_without_sending_their_id(monkeypatch):
    monkeypatch.setattr(vk, "read_vk", lambda *a, **kw: {"items": [
        {"text": "Сколько кубиков?", "from_id": 9},
        {"text": "Примерно два", "from_id": -123, "reply_to_comment": 17},
    ]})
    comments = vk.video_comments("test", "-123_45", "token", 2)
    assert comments["items"][1] == {
        "text": "Примерно два", "timestamp": "", "is_author": True, "is_reply": True,
    }
    assert comments["groups"][0]["examples"] == [comments["items"][0]]


def test_vk_followers_identity_and_zero(monkeypatch):
    monkeypatch.setattr(vk, "project_env", lambda *a: "123")
    monkeypatch.setattr(vk, "read_vk", lambda *a, **kw: {"groups": [{"id": 123, "members_count": 0}]})
    assert m.collect_followers("test", "vk", "ru", "token")["followers"] == 0


def test_vk_read_retries_rate_limit(monkeypatch):
    from app import social_publishers
    calls = []
    def request(*args, **kwargs):
        calls.append(1)
        if len(calls) < 3:
            raise social_publishers.PublicationDeliveryError("VK: Too many requests (code 6)")
        return {"items": []}
    monkeypatch.setattr(social_publishers, "_vk_call", request)
    monkeypatch.setattr(vk.time, "sleep", lambda _: None)
    assert vk.read_vk("test", "video.get", "token") == {"items": []}
    assert len(calls) == 3


def test_shared_oauth_cached_only_for_same_source_and_evicted_on_code_5(monkeypatch, caplog):
    from app import social_publishers as pub
    calls = []
    monkeypatch.setattr(vk, "_tokens", {})
    monkeypatch.setattr(vk.time, "sleep", lambda _: None)
    monkeypatch.setattr(pub, "_vk_credentials_project", lambda slug: "owner" if slug in ("a", "b") else slug)
    monkeypatch.setattr(pub, "_vk_access_token", lambda slug: calls.append(slug) or f"secret-{len(calls)}")
    token = vk.marketer_token("a")
    assert vk.marketer_token("b") == token != vk.marketer_token("other")
    def fail(*args):
        raise pub.PublicationDeliveryError("secret-1 (code 5)")
    monkeypatch.setattr(pub, "_vk_call", fail)
    with pytest.raises(m.MetricsUnavailable, match="код 5"):
        vk.read_vk("a", "video.get", token)
    assert "secret-1" not in caplog.text
    assert vk.marketer_token("b") != token
    assert vk.marketer_token("other") == "secret-2"
    assert calls == ["a", "other", "b"]


def test_corrupt_upload_is_not_a_zero_view_video(monkeypatch):
    item = {"owner_id": -123, "id": 45, "views": 0, "duration": 0, "title": "Файл повреждён при загрузке"}
    monkeypatch.setattr(vk, "project_env", lambda *a: "123")
    monkeypatch.setattr(vk, "read_vk", lambda *a, **kw: {"items": [item]})
    job = {"project_slug": "test", "external_post_id": "-123_45"}
    with pytest.raises(m.MetricsUnavailable, match="повреждён"):
        vk.video_metrics(job, "token")
    item.update(title="Как заменить повреждённую ручку", duration=20)
    assert vk.video_metrics(job, "token")["views"] == 0
