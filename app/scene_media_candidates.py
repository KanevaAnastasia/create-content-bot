"""Helpers for per-scene media candidate history, likes, and selection."""

from __future__ import annotations

import base64
import re
import uuid
from datetime import datetime, UTC
from typing import Any

from .camera_direction import previous_video_frame_is_planned
from .media_file_store import read_media_uri_bytes

DEFAULT_SCENE_VIDEO_SPEED_COEF = 1.0
DEFAULT_VEO_SCENE_VIDEO_SPEED_COEF = 1.1
SCENE_MEDIA_MESSAGE_INDEX_KEY = "scene_media_message_index"
CYRILLIC_CHAR_RE = re.compile(r"[А-Яа-яЁё]")
VIDEO_APPROVED_AT_KEY = "approved_at"
STORY_VISUAL_ALIAS_OF_KEY = "story_visual_alias_of"
VIDEO_MEDIA_REVISION_KEY = "media_revision"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def video_approval_params(params: Any) -> dict[str, Any]:
    return {
        **(params if isinstance(params, dict) else {}),
        VIDEO_APPROVED_AT_KEY: _utc_now_iso(),
    }


def _encode_b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _decode_b64(data: str | None) -> bytes | None:
    raw = str(data or "").strip()
    if not raw:
        return None
    try:
        return base64.b64decode(raw)
    except Exception:
        return None


def _new_candidate_id() -> str:
    return uuid.uuid4().hex


def default_scene_video_speed_coef(scene: dict[str, Any] | None) -> float:
    if not isinstance(scene, dict):
        return DEFAULT_SCENE_VIDEO_SPEED_COEF
    model = str(
        scene.get("model")
        or scene.get("video_model")
        or scene.get("video_provider")
        or scene.get("provider")
        or ""
    ).strip().lower()
    if model.startswith("veo"):
        return DEFAULT_VEO_SCENE_VIDEO_SPEED_COEF
    return DEFAULT_SCENE_VIDEO_SPEED_COEF


def _ensure_image_candidates(scene: dict[str, Any]) -> list[dict[str, Any]]:
    items = scene.get("image_candidates")
    if not isinstance(items, list):
        items = []
        scene["image_candidates"] = items
    return items


def _ensure_video_candidates(scene: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    mapping = scene.get("video_candidates_by_lang")
    if not isinstance(mapping, dict):
        mapping = {}
        scene["video_candidates_by_lang"] = mapping
    out: dict[str, list[dict[str, Any]]] = {}
    for key, value in mapping.items():
        if isinstance(value, list):
            out[str(key)] = value
        else:
            out[str(key)] = []
    scene["video_candidates_by_lang"] = out
    return out


def _legacy_start_image_candidate(scene: dict[str, Any]) -> dict[str, Any] | None:
    image_b64 = str(scene.get("start_frame_image_b64") or "").strip()
    if not image_b64:
        return None
    return {
        "candidate_id": "legacy-start",
        "kind": "start",
        "image_b64": image_b64,
        "created_at": "",
        "liked": False,
        "approved_for_video": True,
    }


def _legacy_end_image_candidate(scene: dict[str, Any]) -> dict[str, Any] | None:
    image_b64 = str(scene.get("end_frame_image_b64") or "").strip()
    if not image_b64:
        return None
    return {
        "candidate_id": "legacy-end",
        "kind": "end",
        "image_b64": image_b64,
        "created_at": "",
        "liked": False,
        "approved_for_video": True,
    }


def legacy_video_candidate(scene: dict[str, Any], language: str) -> dict[str, Any] | None:
    results = scene.get("video_results_by_lang")
    if not isinstance(results, dict):
        return None
    item = results.get(language)
    if not isinstance(item, dict):
        return None
    video_b64 = str(item.get("video_b64") or "").strip()
    if not video_b64:
        return None
    approvals = scene.get("video_approvals_by_lang")
    approved = isinstance(approvals, dict) and bool(approvals.get(language))
    return {
        "candidate_id": f"legacy-video-{language}",
        "language": language,
        "video_b64": video_b64,
        "created_at": "",
        "liked": False,
        "approved_for_production": approved,
        "speed_coef": default_scene_video_speed_coef(scene),
        "source_image_candidate_id": None,
    }


def register_image_candidate(
    scene: dict[str, Any],
    *,
    kind: str,
    image_bytes: bytes,
) -> dict[str, Any]:
    candidate = {
        "candidate_id": _new_candidate_id(),
        "kind": str(kind or "start"),
        "image_b64": _encode_b64(image_bytes),
        "created_at": _utc_now_iso(),
        "liked": False,
        "approved_for_video": False,
    }
    _ensure_image_candidates(scene).append(candidate)
    return candidate


def register_video_candidate(
    scene: dict[str, Any],
    *,
    language: str,
    video_bytes: bytes,
    source_image_candidate_id: str | None = None,
    speed_coef: float | None = None,
) -> dict[str, Any]:
    lang = str(language or "ru").strip().lower() or "ru"
    candidate = {
        "candidate_id": _new_candidate_id(),
        "language": lang,
        "video_b64": _encode_b64(video_bytes),
        "created_at": _utc_now_iso(),
        "liked": False,
        "approved_for_production": False,
        "speed_coef": float(speed_coef if speed_coef is not None else default_scene_video_speed_coef(scene)),
        "source_image_candidate_id": source_image_candidate_id,
    }
    mapping = _ensure_video_candidates(scene)
    bucket = mapping.get(lang)
    if not isinstance(bucket, list):
        bucket = []
        mapping[lang] = bucket
    bucket.append(candidate)
    scene["video_candidates_by_lang"] = mapping
    return candidate


def image_candidates_for_kind(scene: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    out = [
        item
        for item in _ensure_image_candidates(scene)
        if isinstance(item, dict) and str(item.get("kind") or "start") == kind
    ]
    if out:
        return out
    if kind == "end":
        legacy = _legacy_end_image_candidate(scene)
    else:
        legacy = _legacy_start_image_candidate(scene)
    return [legacy] if legacy is not None else []


def resolve_scene_image_for_video(scene: dict[str, Any], *, kind: str = "start") -> dict[str, Any] | None:
    candidates = image_candidates_for_kind(scene, kind)
    if not candidates:
        return None
    liked = [item for item in candidates if bool(item.get("liked"))]
    if liked:
        return liked[-1]
    return candidates[-1]


def resolve_scene_video_for_production(scene: dict[str, Any], language: str) -> dict[str, Any] | None:
    lang = str(language or "ru").strip().lower() or "ru"
    mapping = _ensure_video_candidates(scene)
    bucket = mapping.get(lang)
    candidates = [item for item in bucket if isinstance(item, dict)] if isinstance(bucket, list) else []
    if not candidates:
        legacy = legacy_video_candidate(scene, lang)
        return legacy
    approved = [item for item in candidates if bool(item.get("approved_for_production"))]
    if approved:
        liked_approved = [item for item in approved if bool(item.get("liked"))]
        return liked_approved[-1] if liked_approved else approved[-1]
    liked = [item for item in candidates if bool(item.get("liked"))]
    if liked:
        return liked[-1]
    return candidates[-1]


def resolve_latest_approved_scene_video_for_final_build(
    scene: dict[str, Any],
    language: str,
) -> dict[str, Any] | None:
    lang = str(language or "ru").strip().lower() or "ru"
    mapping = _ensure_video_candidates(scene)
    bucket = mapping.get(lang)
    candidates = [item for item in bucket if isinstance(item, dict)] if isinstance(bucket, list) else []
    story_source = (
        resolve_latest_approved_scene_video_for_final_build(scene, "ru")
        if lang != "ru" and str(scene.get("generation_mode") or "").strip().lower() == "story"
        else None
    )
    approved = [
        item
        for item in candidates
        if bool(item.get("approved_for_production"))
        and _candidate_matches_final_build_language(item, lang)
        and not story_visual_alias_source_id(item)
    ]
    if approved:
        return most_recent_video_approval(approved)
    # Story visuals are deliberately generated once as silent Russian clips.
    # Localized final builds add their own narration and subtitles, so an EN
    # track must reuse the approved visual instead of requiring a duplicate
    # paid video generation for every scene.
    if story_source is not None:
        return story_source
    legacy = legacy_video_candidate(scene, lang)
    if legacy is not None and bool(legacy.get("approved_for_production")):
        return legacy
    return None


def story_visual_alias_source_id(candidate: dict[str, Any]) -> str:
    params = candidate.get("generation_params_json")
    persisted = params.get(STORY_VISUAL_ALIAS_OF_KEY) if isinstance(params, dict) else None
    return str(persisted or candidate.get(STORY_VISUAL_ALIAS_OF_KEY) or "")


def video_candidate_media_revision(candidate: dict[str, Any]) -> str:
    params = candidate.get("generation_params_json")
    return str(params.get(VIDEO_MEDIA_REVISION_KEY) or "") if isinstance(params, dict) else ""


def most_recent_video_approval(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    # Historical rows predate approval timestamps and are restored in creation order.
    selected = candidates[-1]
    latest_at = ""
    for candidate in candidates:
        params = candidate.get("generation_params_json")
        approved_at = str(params.get(VIDEO_APPROVED_AT_KEY) or "") if isinstance(params, dict) else ""
        if approved_at and approved_at >= latest_at:
            selected, latest_at = candidate, approved_at
    return selected


def approved_scene_video_cut(scenes: list[dict[str, Any]], language: str) -> list[list[str | float]]:
    """Stable ordered selection shared by the bot session and persisted render plan."""
    cut: list[list[str | float]] = []
    for scene in scenes:
        candidate = resolve_latest_approved_scene_video_for_final_build(scene, language)
        if not candidate or not candidate.get("candidate_id"):
            return []
        entry = [
            str(candidate["candidate_id"]),
            parse_speed_coef(candidate.get("speed_coef")) or default_scene_video_speed_coef(scene),
        ]
        revision = video_candidate_media_revision(candidate)
        if revision:
            entry.append(revision)
        cut.append(entry)
    return cut


def scene_has_narration(scene: dict[str, Any]) -> bool:
    """Whether a scene belongs to a narrated format, including Story's external master audio."""
    if bool(scene.get("voice_needed")):
        return True
    speech = scene.get("speech_by_lang")
    if isinstance(speech, dict) and any(str(value or "").strip() for value in speech.values()):
        return True
    tts = scene.get("tts")
    if isinstance(tts, dict) and any(
        str(tts.get(key) or "").strip()
        for key in ("text", "text_ru", "text_en", "voiceover_text")
    ):
        return True
    return (
        str(scene.get("generation_mode") or "").strip().lower() == "story"
        and bool(str(scene.get("text") or scene.get("narration_excerpt") or "").strip())
    )


def continuation_source_for_scene(
    session: dict[str, Any],
    scenes: list[dict[str, Any]],
    scene_index: int,
) -> tuple[str, dict[str, Any]] | None:
    """Return the approved previous video that may seed this Kling narration scene."""
    if scene_index <= 0 or scene_index >= len(scenes):
        return None
    scene = scenes[scene_index]
    previous = scenes[scene_index - 1]
    if not isinstance(scene, dict) or not isinstance(previous, dict):
        return None
    if not (scene_has_narration(scene) or previous_video_frame_is_planned(previous, scene)):
        return None
    model = str(
        scene.get("model")
        or scene.get("video_model")
        or scene.get("video_provider")
        or scene.get("provider")
        or ""
    ).strip().lower()
    if not model.startswith("kling"):
        return None

    languages: list[str] = []
    requested = [str(item).strip().lower() for item in (session.get("target_languages") or []) if str(item).strip()]
    language_index = int(session.get("scene_media_language_index", 0) or 0)
    if 0 <= language_index < len(requested):
        languages.append(requested[language_index])
    languages.extend(requested)
    for mapping_name in ("speech_by_lang", "video_prompt_by_lang"):
        mapping = scene.get(mapping_name)
        if isinstance(mapping, dict):
            languages.extend(str(key).strip().lower() for key in mapping if str(key).strip())
    languages.append("ru")

    for language in dict.fromkeys(languages):
        source = resolve_latest_approved_scene_video_for_final_build(previous, language)
        if source is not None:
            return language, source
    return None


def video_candidate_bytes(candidate: dict[str, Any] | None) -> bytes | None:
    if not isinstance(candidate, dict):
        return None
    return _decode_b64(str(candidate.get("video_b64") or "")) or read_media_uri_bytes(
        str(candidate.get("media_uri") or "")
    )


def latest_scene_video_candidate(scene: dict[str, Any], language: str) -> dict[str, Any] | None:
    lang = str(language or "ru").strip().lower() or "ru"
    mapping = _ensure_video_candidates(scene)
    bucket = mapping.get(lang)
    if isinstance(bucket, list) and bucket:
        return bucket[-1]
    return legacy_video_candidate(scene, lang)


def find_image_candidate(scene: dict[str, Any], candidate_id: str) -> dict[str, Any] | None:
    for item in _ensure_image_candidates(scene):
        if isinstance(item, dict) and str(item.get("candidate_id") or "") == candidate_id:
            return item
    return None


def find_video_candidate(scene: dict[str, Any], language: str, candidate_id: str) -> dict[str, Any] | None:
    mapping = _ensure_video_candidates(scene)
    bucket = mapping.get(str(language or "ru").strip().lower() or "ru")
    if not isinstance(bucket, list):
        return None
    for item in bucket:
        if isinstance(item, dict) and str(item.get("candidate_id") or "") == candidate_id:
            return item
    return None


def _speech_text_from_prompt(prompt: Any) -> str:
    raw = str(prompt or "")
    terminator_re = re.compile(
        r"(?is)\s+(?="
        r"(?:voice_lock(?:_[a-z0-9]+)*|speech_timing_plan|veo3_framing|framing)\s*:"
        r"|\b(?:natural-fast spoken delivery|render this video|never use horizontal landscape framing)\b"
        r")"
    )
    match = re.search(r"(?is)\bCHARACTERS\s+SPEAKS:\s*", raw)
    direct = ""
    if match:
        tail = raw[match.end() :]
        terminator = terminator_re.search(tail)
        newline_at = tail.find("\n")
        stop_at = len(tail)
        if terminator is not None:
            stop_at = min(stop_at, terminator.start())
        if newline_at >= 0:
            stop_at = min(stop_at, newline_at)
        direct = " ".join(tail[:stop_at].split())
    if direct:
        return direct
    parts: list[str] = []
    collecting = False
    for line in raw.splitlines():
        if re.search(r"(?i)\bspeech_timing_plan\s*:", line):
            collecting = True
            tail = re.sub(r"(?is)^.*?\bspeech_timing_plan\s*:\s*", "", line).strip()
            terminator = terminator_re.search(tail)
            if terminator is not None:
                tail = tail[: terminator.start()].strip()
            if tail:
                parts.append(tail)
            continue
        if not collecting:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith("-"):
            break
        text = re.sub(
            r"^\s*-\s*(?:\d+(?:[\.,]\d+)?\s*-\s*\d+(?:[\.,]\d+)?s?\s*:\s*)?",
            "",
            stripped,
        ).strip()
        terminator = terminator_re.search(text)
        if terminator is not None:
            text = text[: terminator.start()].strip()
        if text:
            parts.append(text)
    return " ".join(" ".join(parts).split())


def _candidate_language_snapshot_text(candidate: dict[str, Any], language: str) -> str:
    lang = str(language or "").strip().lower()
    parts: list[str] = []
    speech_map = candidate.get("speech_by_lang")
    if isinstance(speech_map, dict) and str(speech_map.get(lang) or "").strip():
        parts.append(str(speech_map.get(lang) or "").strip())
    prompt_map = candidate.get("video_prompt_by_lang")
    if isinstance(prompt_map, dict):
        from_prompt = _speech_text_from_prompt(prompt_map.get(lang))
        if from_prompt:
            parts.append(from_prompt)
    return " ".join(parts).strip()


def _candidate_matches_final_build_language(candidate: dict[str, Any], language: str) -> bool:
    lang = str(language or "").strip().lower()
    if lang != "ru":
        return True
    text = _candidate_language_snapshot_text(candidate, lang)
    return not text or bool(CYRILLIC_CHAR_RE.search(text))


def mark_image_candidate_approved(scene: dict[str, Any], candidate_id: str | None) -> dict[str, Any] | None:
    if not candidate_id:
        return None
    candidate = find_image_candidate(scene, candidate_id)
    if candidate is not None:
        candidate["approved_for_video"] = True
    return candidate


def mark_video_candidate_approved(
    scene: dict[str, Any],
    language: str,
    candidate_id: str | None,
    *,
    speed_coef: float | None = None,
) -> dict[str, Any] | None:
    if not candidate_id:
        return None
    candidate = find_video_candidate(scene, language, candidate_id)
    if candidate is None:
        return None
    candidate["approved_for_production"] = True
    candidate["generation_params_json"] = video_approval_params(candidate.get("generation_params_json"))
    if speed_coef is not None:
        candidate["speed_coef"] = float(speed_coef)
    else:
        candidate["speed_coef"] = float(candidate.get("speed_coef") or default_scene_video_speed_coef(scene))
    return candidate


def set_candidate_liked(
    scene: dict[str, Any],
    *,
    media_type: str,
    candidate_id: str,
    liked: bool,
    language: str | None = None,
) -> dict[str, Any] | None:
    if media_type == "video":
        candidate = find_video_candidate(scene, str(language or "ru"), candidate_id)
    else:
        candidate = find_image_candidate(scene, candidate_id)
    if candidate is not None:
        candidate["liked"] = bool(liked)
    return candidate


def register_media_message_candidate(
    session: dict[str, Any],
    *,
    message_id: int | None,
    scene_idx: int,
    media_type: str,
    candidate_id: str,
    language: str | None = None,
    kind: str | None = None,
) -> None:
    if message_id is None:
        return
    raw = session.get(SCENE_MEDIA_MESSAGE_INDEX_KEY)
    if not isinstance(raw, dict):
        raw = {}
    raw[str(message_id)] = {
        "scene_idx": int(scene_idx),
        "media_type": str(media_type),
        "candidate_id": str(candidate_id),
        "language": str(language).strip().lower() if language else None,
        "kind": str(kind).strip().lower() if kind else None,
    }
    session[SCENE_MEDIA_MESSAGE_INDEX_KEY] = raw


def get_media_message_candidate(session: dict[str, Any], message_id: int | None) -> dict[str, Any] | None:
    if message_id is None:
        return None
    raw = session.get(SCENE_MEDIA_MESSAGE_INDEX_KEY)
    if not isinstance(raw, dict):
        return None
    item = raw.get(str(message_id))
    return item if isinstance(item, dict) else None


def resolve_candidate_by_message(
    session: dict[str, Any],
    production_scenes: list[dict[str, Any]],
    *,
    message_id: int | None,
    liked: bool,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    meta = get_media_message_candidate(session, message_id)
    if meta is None:
        return None
    scene_idx = int(meta.get("scene_idx", -1))
    if scene_idx < 0 or scene_idx >= len(production_scenes):
        return None
    scene = production_scenes[scene_idx]
    candidate = set_candidate_liked(
        scene,
        media_type=str(meta.get("media_type") or "image"),
        candidate_id=str(meta.get("candidate_id") or ""),
        language=str(meta.get("language") or "") or None,
        liked=liked,
    )
    if candidate is None:
        return None
    return scene, candidate


def selected_image_bytes_for_video(scene: dict[str, Any], *, kind: str = "start") -> bytes | None:
    selected = resolve_scene_image_for_video(scene, kind=kind)
    if selected is None:
        return None
    try:
        stored = read_media_uri_bytes(selected.get("media_uri"))
    except OSError:
        stored = None
    return stored or _decode_b64(selected.get("image_b64"))


def selected_video_bytes_for_production(scene: dict[str, Any], language: str) -> bytes | None:
    selected = resolve_scene_video_for_production(scene, language)
    return video_candidate_bytes(selected)


def parse_speed_coef(value: str | float | int | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        coef = float(value)
    else:
        raw = str(value).strip().replace(",", ".")
        if not raw:
            return None
        try:
            coef = float(raw)
        except ValueError:
            return None
    if coef <= 0:
        return None
    return coef
