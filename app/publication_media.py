"""Publication delivery files and signed public media URLs."""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import os
import subprocess
import uuid
from pathlib import Path

from .env_utils import load_env_file


def _signing_key() -> bytes:
    load_env_file()
    value = (os.getenv("PUBLICATION_MEDIA_SIGNING_KEY") or "").strip()
    if not value:
        raise RuntimeError("PUBLICATION_MEDIA_SIGNING_KEY is required for public publication media URLs.")
    return value.encode("utf-8")


def publication_media_token(job_id: object, video_path: str | Path) -> str:
    message = f"{job_id}:{Path(video_path).resolve()}".encode("utf-8")
    return hmac.new(_signing_key(), message, hashlib.sha256).hexdigest()


def publication_media_token_is_valid(job_id: object, video_path: str | Path, token: str) -> bool:
    return hmac.compare_digest(publication_media_token(job_id, video_path), str(token or ""))


class PublicationDeliveryError(RuntimeError):
    """A platform rejected or could not complete a publication request."""


def prepare_publication_master(job) -> bool:
    """Pin one 4K master per language before any platform starts uploading."""
    from .post_production import (
        _has_audio_stream, _media_duration, _resolve_ffmpeg, _upscale_master_to_4k,
        _upscaled_dimensions_for_render, _video_dimensions,
    )

    payload = job.payload_json or {}
    digest = payload.get("video_sha256")
    # Never substitute media under an existing remote session or recovery consent.
    if not digest or payload.get("lower_quality_1080") is True or any(
        payload.get(key) for key in (
            "instagram_upload", "instagram_url_recovery", "youtube_upload", "vk_upload_started_at",
            "tiktok_publish_id", "zernio_request", "zernio_post_id",
        )
    ):
        return False
    path = Path(job.video_path)
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise PublicationDeliveryError("Файл публикации изменился после подтверждения.")
        width, height = _video_dimensions(path)
        if not width or not height:
            raise PublicationDeliveryError("Не удалось определить разрешение видео для публикации.")
        if min(width, height) >= 2160 and max(width, height) >= 3840:
            return False
        # All platforms and Trial Reels in a bundle share the same source.
        fcntl.flock(source, fcntl.LOCK_EX)
        target = _upscaled_dimensions_for_render(width, height)
        output = path.with_name(f"{path.stem}.{digest[:16]}.4k.mp4")
        duration = _media_duration(path)
        has_audio = _has_audio_stream(path)

        def valid_master(candidate: Path) -> bool:
            if candidate.is_symlink() or not candidate.is_file() or _video_dimensions(candidate) != target:
                return False
            actual = _media_duration(candidate)
            return bool(duration and actual and abs(actual - duration) < 0.2
                        and _has_audio_stream(candidate) == has_audio)

        if not valid_master(output):
            temp = output.with_name(f".{output.stem}.{uuid.uuid4().hex}.tmp.mp4")
            try:
                _upscale_master_to_4k(
                    ffmpeg=_resolve_ffmpeg(), src_path=path, dest_path=temp,
                    target_width=target[0], target_height=target[1], fps=None, fit=True,
                )
                if not valid_master(temp):
                    raise PublicationDeliveryError("Не удалось подготовить 4K. Загрузка остановлена.")
                os.replace(temp, output)
            finally:
                temp.unlink(missing_ok=True)
        with output.open("rb") as master:
            master_digest = hashlib.file_digest(master, "sha256").hexdigest()
    job.video_path = str(output)
    job.payload_json = {
        **payload, "selected_video_path": str(path), "selected_video_sha256": digest,
        "video_path": str(output), "video_sha256": master_digest,
    }
    return True


def original_or_reduced_video(job) -> Path:
    source = Path(job.video_path)
    if (job.payload_json or {}).get("lower_quality_1080") is True:
        return prepare_1080_video(source, reduced=True)
    return source


def delivery_1080_path(video_path: Path, *, reduced: bool = False) -> Path:
    profile = "reduced1080" if reduced else "normal1080"
    return video_path.with_name(f"{video_path.stem}.{profile}.mp4")


def prepare_1080_video(video_path: Path, *, reduced: bool = False) -> Path:
    from .ai_approval_service import _resolve_ffmpeg

    output_path = delivery_1080_path(video_path, reduced=reduced)
    # A Trial Reel and its regular publication can share this exact source.
    # Preserve the cached file's mtime, which is part of the resumable upload fingerprint.
    with video_path.open("rb") as source:
        fcntl.flock(source, fcntl.LOCK_EX)
        if (output_path.is_file() and output_path.stat().st_size > 0
                and output_path.stat().st_mtime_ns >= os.fstat(source.fileno()).st_mtime_ns):
            return output_path
        ffmpeg = _resolve_ffmpeg()
        if not ffmpeg:
            raise PublicationDeliveryError("Cannot prepare 1080p video without ffmpeg.")
        return _encode_1080_video(video_path, output_path, ffmpeg, reduced=reduced)


def _encode_1080_video(video_path: Path, output_path: Path, ffmpeg: str, *, reduced: bool) -> Path:
    temp_path = output_path.with_name(
        f".{output_path.stem}.{uuid.uuid4().hex}.tmp.mp4"
    )
    max_rate = "8M" if reduced else "20M"
    buffer_size = "16M" if reduced else "40M"
    # Evaluate after ffmpeg applies display rotation, including phone footage.
    scale_filter = "scale=w='if(lte(iw,ih),1080,-2)':h='if(lte(iw,ih),-2,1080)':flags=lanczos"
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(video_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-vf",
        scale_filter,
        "-c:v",
        "libx264",
        "-profile:v",
        "baseline",
        "-pix_fmt",
        "yuv420p",
        "-r",
        "30",
        "-fps_mode",
        "cfr",
        "-g",
        "60",
        "-keyint_min",
        "60",
        "-sc_threshold",
        "0",
        "-bf",
        "0",
        "-preset",
        "fast",
        "-crf",
        "25" if reduced else "21",
        "-maxrate",
        max_rate,
        "-bufsize",
        buffer_size,
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        str(temp_path),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, text=True, timeout=900)
        os.replace(temp_path, output_path)
    except (OSError, subprocess.SubprocessError) as exc:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        detail = str(getattr(exc, "stderr", "") or exc).strip()
        raise PublicationDeliveryError(
            f"1080p video preparation failed: {detail[:1000]}"
        ) from exc
    return output_path
