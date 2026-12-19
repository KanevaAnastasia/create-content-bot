"""Read-only VK metrics, scoped to the configured community."""
import logging
import re
import threading
import time

from .publication_config import project_env, shared_env

logger = logging.getLogger(__name__)
_read_lock = threading.Lock()
_token_lock = threading.Lock()
_tokens = {}


def marketer_token(slug):
    """Share one short-lived access token across concurrent reports of the same VK user."""
    from .social_publishers import _vk_access_token, _vk_credentials_project

    source = _vk_credentials_project(slug)
    with _token_lock:
        token, until = _tokens.get(source, ("", 0))
        if time.monotonic() >= until:
            token = _vk_access_token(slug)
            _tokens[source] = (token, time.monotonic() + 600)
        return token


def read_vk(slug, method, token, **params):
    from .social_publishers import _vk_call
    from .marketer import MetricsUnavailable
    if method not in {"groups.getById", "video.get", "video.search", "video.getComments", "wall.getById"}:
        raise ValueError("Read-only VK method required")
    # Both projects can share one VK user: avoid parallel request bursts.
    with _read_lock:
        for attempt in range(3):
            try:
                return _vk_call(method, token, shared_env("VK_API_VERSION", "5.199"), **params)
            except Exception as exc:
                match = re.search(r"\(code (\d+)\)$", str(exc))
                code = match.group(1) if match else "unknown"
                if code == "6" and attempt < 2:
                    time.sleep(attempt + 1)
                    continue
                logger.warning("VK marketer project=%s method=%s code=%s", slug, method, code)
                if code == "5":
                    with _token_lock:
                        for source, cached in list(_tokens.items()):
                            if cached[0] == token:
                                del _tokens[source]
                    raise MetricsUnavailable("VK отклонил токен доступа (код 5).") from None
                if method == "video.search" and code == "1051":
                    raise MetricsUnavailable("VK не разрешает этому типу профиля искать чужие видео (код 1051).") from None
                raise MetricsUnavailable("VK: не удалось прочитать статистику; проверьте доступ и существование публикации.") from None
            finally:
                time.sleep(0.4)


def group_id(slug):
    from .marketer import MetricsUnavailable
    value = project_env(slug, "VK_GROUP_ID_RU")
    if not re.fullmatch(r"[1-9]\d*", value):
        raise MetricsUnavailable("Не настроено VK-сообщество проекта.")
    return value


def followers(slug, token):
    from .marketer import MetricsUnavailable, number
    group = group_id(slug)
    rows = read_vk(slug, "groups.getById", token, group_ids=group, fields="members_count").get("groups", [])
    item = next((r for r in rows if str(r.get("id")) == group), None)
    if item is None:
        raise MetricsUnavailable("VK вернул другое сообщество.")
    return group, number(item.get("members_count"))


def video_metrics(job, token):
    from .marketer import METRICS, MetricsUnavailable, number
    from .social_publishers import _vk_video_is_corrupt
    slug = job["project_slug"]
    group = group_id(slug)
    post_id = str(job.get("external_post_id") or "")
    if not re.fullmatch(r"-" + re.escape(group) + r"_\d+", post_id):
        raise MetricsUnavailable("VK: владелец видео не совпадает с сообществом проекта.")
    rows = read_vk(slug, "video.get", token, videos=post_id, extended=1).get("items", [])
    item = next((r for r in rows if f"{r.get('owner_id')}_{r.get('id')}" == post_id), None)
    if item is None:
        raise MetricsUnavailable("VK-видео недоступно или удалено.")
    if item.get("duration") == 0 and _vk_video_is_corrupt(item):
        raise MetricsUnavailable("VK сообщил, что файл повреждён при загрузке. Статистика ролика недоступна.")
    values = dict.fromkeys(METRICS)
    values.update(views=number(item.get("views")), comments=number(item.get("comments")),
                  likes=number((item.get("likes") or {}).get("count")),
                  shares=number((item.get("reposts") or {}).get("count")))
    return values


def video_comments(slug, video_id, token, count):
    from datetime import datetime, timezone
    from .marketer import MetricsUnavailable
    from .marketer_comments import summarize_comments
    if count == 0:
        return summarize_comments([])
    owner, ident = video_id.split("_")
    try:
        data = read_vk(slug, "video.getComments", token, owner_id=owner, video_id=ident, count=30, sort="desc")
        items = [{"text": r.get("text"), "timestamp": datetime.fromtimestamp(r["date"], timezone.utc).isoformat() if r.get("date") else "",
                  "is_author": str(r.get("from_id")) == owner,
                  "is_reply": bool(r.get("reply_to_comment") or r.get("reply_to_user"))}
                 for r in data.get("items", []) if r.get("text")]
        return summarize_comments(items, (data.get("count") or 0) > len(items))
    except MetricsUnavailable as exc:
        return {"warning": str(exc)}
