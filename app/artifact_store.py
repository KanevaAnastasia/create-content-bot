"""Persistent artifact index for generation runs."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select

from .db import SessionLocal
from .generation_store import ensure_generation_run_for_session
from .models import ChatSession, GenerationArtifact, Scene, SceneImageCandidate, SceneVideoCandidate
from .yandex_disk import upload_file_to_yandex_disk, yandex_disk_upload_required

logger = logging.getLogger("bot.artifacts")


def _run_and_scene_map_for_session(session: dict[str, Any]) -> tuple[str | None, dict[int, str]]:
    if session.get("guest_mode") is not True:
        return ensure_generation_run_for_session(session)
    run_id = str(session.get("generation_run_id") or "").strip() or None
    raw_map = session.get("scene_db_ids_by_index")
    scene_map: dict[int, str] = {}
    if isinstance(raw_map, dict):
        for raw_index, raw_scene_id in raw_map.items():
            try:
                index = int(raw_index)
                scene_id = str(uuid.UUID(str(raw_scene_id)))
            except (TypeError, ValueError, AttributeError):
                continue
            scene_map[index] = scene_id
    return run_id, scene_map


def _scene_uuid_for_map(scene_map: dict[int, str], scene_idx: int | None) -> uuid.UUID | None:
    if scene_idx is None:
        return None
    raw = scene_map.get(int(scene_idx))
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        return None


def persist_generation_artifact(
    session: dict[str, Any],
    *,
    artifact_type: str,
    label: str,
    uri: str,
    scene_idx: int | None = None,
    language: str | None = None,
    mime_type: str | None = None,
    payload: dict[str, Any] | None = None,
) -> str | None:
    """Upsert one human-readable artifact link for the session run."""
    uri = str(uri or "").strip()
    if not uri:
        return None
    try:
        run_id_str, scene_map = _run_and_scene_map_for_session(session)
        if not run_id_str:
            return None
        run_id = uuid.UUID(run_id_str)
        scene_id = _scene_uuid_for_map(scene_map, scene_idx)
        normalized_language = str(language or "").strip().lower() or None
        with SessionLocal() as db:
            row = (
                db.execute(
                    select(GenerationArtifact).where(
                        GenerationArtifact.run_id == run_id,
                        GenerationArtifact.artifact_type == str(artifact_type),
                        GenerationArtifact.uri == uri,
                        GenerationArtifact.language == normalized_language,
                    )
                )
                .scalars()
                .first()
            )
            if row is None:
                row = GenerationArtifact(
                    run_id=run_id,
                    scene_id=scene_id,
                    artifact_type=str(artifact_type),
                    label=str(label).strip() or str(artifact_type),
                    uri=uri,
                    language=normalized_language,
                    mime_type=mime_type,
                    payload_json=payload or {},
                )
                db.add(row)
            else:
                row.scene_id = scene_id
                row.label = str(label).strip() or row.label
                row.mime_type = mime_type
                row.payload_json = payload or {}
            db.commit()
            return str(row.id)
    except Exception:
        logger.exception("artifact.persist_failed type=%s uri=%s", artifact_type, uri)
        return None


def file_uri(path: str | Path) -> str:
    raw = str(path).strip()
    if raw.startswith(("file://", "http://", "https://", "gs://", "db://")):
        return raw
    return f"file://{raw}"


def persist_post_production_artifacts(session: dict[str, Any], post: dict[str, Any], *, archive: bool = True) -> bool:
    """Index completed renders under the final artifact types used by the admin."""
    renders = post.get("renders_by_language")
    if not isinstance(renders, dict):
        return False
    saved_artifacts = []
    for language, variants in renders.items():
        if not isinstance(variants, dict):
            continue
        for variant_key, payload in variants.items():
            if not isinstance(payload, dict):
                continue
            video_path = str(payload.get("video_path") or "").strip()
            if not video_path:
                continue
            label_by_variant = {
                "clean": f"Final clean master ({language})",
                "upscaled_4k": f"Final 4K upscaled master ({language})",
                "subtitled_music": f"Final subtitled/music master ({language})",
                "titled_subtitled_music": f"Final titled/subtitled/music master ({language})",
            }
            default_label = label_by_variant.get(str(variant_key), f"Final {variant_key} master ({language})")
            label = str(payload.get("label") or default_label)
            artifact_payload = {
                "video_path": video_path,
                "width": payload.get("width"),
                "height": payload.get("height"),
                "artifact_bundle_key": post.get("artifact_bundle_key"),
                "source_variant": payload.get("source_variant"),
                "source_video_path": payload.get("source_video_path"),
                "subtitle_fingerprint": payload.get("subtitle_fingerprint"),
                "scene_video_fingerprint": payload.get("scene_video_fingerprint"),
                "approved_scene_fingerprint": payload.get("approved_scene_fingerprint"),
                "subtitles_burned": payload.get("subtitles_burned"),
                "subtitle_style": payload.get("subtitle_style"),
            }
            artifact_payload = {key: value for key, value in artifact_payload.items() if value is not None}
            if archive:
                try:
                    upload_result = upload_file_to_yandex_disk(
                        video_path,
                        bundle_key=str(post.get("artifact_bundle_key") or ""),
                        filename=Path(video_path).name,
                    )
                except Exception as exc:
                    if yandex_disk_upload_required():
                        raise
                    logger.warning(
                        "artifact.yandex_disk_upload_failed type=%s path=%s err=%s", variant_key, video_path, exc,
                    )
                    artifact_payload["yandex_disk"] = {"status": "failed", "error": str(exc)[:1000]}
                else:
                    if upload_result is not None:
                        artifact_payload["yandex_disk"] = upload_result.as_payload()
            saved_artifacts.append(persist_generation_artifact(
                session,
                artifact_type=f"final_{variant_key}",
                label=label,
                uri=file_uri(video_path),
                language=str(language),
                mime_type="video/mp4",
                payload=artifact_payload,
            ))
    return bool(saved_artifacts) and all(saved_artifacts)


def _upsert_artifact_row(
    db,
    *,
    run_id: uuid.UUID,
    scene_id: uuid.UUID | None,
    artifact_type: str,
    label: str,
    uri: str,
    language: str | None = None,
    mime_type: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    normalized_language = str(language or "").strip().lower() or None
    row = (
        db.execute(
            select(GenerationArtifact).where(
                GenerationArtifact.run_id == run_id,
                GenerationArtifact.artifact_type == artifact_type,
                GenerationArtifact.uri == uri,
                GenerationArtifact.language == normalized_language,
            )
        )
        .scalars()
        .first()
    )
    if row is None:
        db.add(
            GenerationArtifact(
                run_id=run_id,
                scene_id=scene_id,
                artifact_type=artifact_type,
                label=label,
                uri=uri,
                language=normalized_language,
                mime_type=mime_type,
                payload_json=payload or {},
            )
        )
        return
    row.scene_id = scene_id
    row.label = label
    row.mime_type = mime_type
    row.payload_json = payload or {}


def backfill_generation_artifacts() -> int:
    """Backfill artifact links for existing runs, candidates and final renders."""
    count = 0
    with SessionLocal() as db:
        image_rows = (
            db.execute(select(SceneImageCandidate, Scene).join(Scene, SceneImageCandidate.scene_id == Scene.id))
            .all()
        )
        for row, scene in image_rows:
            _upsert_artifact_row(
                db,
                run_id=scene.run_id,
                scene_id=scene.id,
                artifact_type=f"scene_{row.kind}_image",
                label=f"Scene {scene.scene_order} {row.kind} frame",
                uri=f"db://scene_image_candidates/{row.candidate_id}",
                mime_type="image/png",
                payload={
                    "candidate_id": row.candidate_id,
                    "kind": row.kind,
                    "liked": row.liked,
                    "approved_for_video": row.approved_for_video,
                },
            )
            count += 1

        video_rows = (
            db.execute(select(SceneVideoCandidate, Scene).join(Scene, SceneVideoCandidate.scene_id == Scene.id))
            .all()
        )
        for row, scene in video_rows:
            _upsert_artifact_row(
                db,
                run_id=scene.run_id,
                scene_id=scene.id,
                artifact_type="scene_video_candidate",
                label=f"Scene {scene.scene_order} video candidate ({row.language})",
                uri=f"db://scene_video_candidates/{row.candidate_id}",
                language=row.language,
                mime_type="video/mp4",
                payload={
                    "candidate_id": row.candidate_id,
                    "language": row.language,
                    "liked": row.liked,
                    "approved_for_production": row.approved_for_production,
                    "speed_coef": row.speed_coef,
                    "source_image_candidate_id": row.source_image_candidate_id,
                },
            )
            count += 1

        sessions = db.execute(select(ChatSession).where(ChatSession.generation_run_id.is_not(None))).scalars().all()
        for chat_session in sessions:
            session_json = dict(chat_session.session_json or {})
            production = session_json.get("production")
            post = production.get("post_production") if isinstance(production, dict) else None
            renders = post.get("renders_by_language") if isinstance(post, dict) else None
            if not isinstance(renders, dict):
                continue
            for language, variants in renders.items():
                if not isinstance(variants, dict):
                    continue
                for variant_key, payload in variants.items():
                    if not isinstance(payload, dict):
                        continue
                    video_path = str(payload.get("video_path") or "").strip()
                    if not video_path:
                        continue
                    label_by_variant = {
                        "clean": f"Final clean master ({language})",
                        "upscaled_4k": f"Final 4K upscaled master ({language})",
                        "subtitled_music": f"Final subtitled/music master ({language})",
                        "titled_subtitled_music": f"Final titled/subtitled/music master ({language})",
                    }
                    label = label_by_variant.get(str(variant_key), f"Final {variant_key} master ({language})")
                    _upsert_artifact_row(
                        db,
                        run_id=chat_session.generation_run_id,
                        scene_id=None,
                        artifact_type=f"final_{variant_key}",
                        label=label,
                        uri=file_uri(video_path),
                        language=str(language),
                        mime_type="video/mp4",
                        payload={
                            "video_path": video_path,
                            "width": payload.get("width"),
                            "height": payload.get("height"),
                            "artifact_bundle_key": post.get("artifact_bundle_key"),
                            "scene_video_fingerprint": payload.get("scene_video_fingerprint"),
                        },
                    )
                    count += 1
        db.commit()
    return count
