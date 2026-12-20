"""Size-limited Instagram copies. Never modify the shared publication master."""
from __future__ import annotations

import fcntl
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

from .publication_media import PublicationDeliveryError

LIMIT = 1_000_000_000


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def delivery_path(job, source: Path) -> Path:
    saved = (job.payload_json or {}).get("instagram_copy") or {}
    if source.stat().st_size <= LIMIT:
        return source
    # Derive the only permissible sibling path, including in the public view.
    if saved.get("source") != str(source) or not saved.get("sha256"):
        raise ValueError("Копия для Instagram ещё не подготовлена.")
    return source.with_name(f"{source.stem}.ig-{job.id}.mp4")


def prepare_delivery(job, source: Path) -> Path:
    from .post_production import _has_audio_stream, _media_duration, _resolve_ffmpeg, _video_dimensions

    if source.stat().st_size <= LIMIT:
        return source
    payload = job.payload_json or {}
    target = source.with_name(f"{source.stem}.ig-{job.id}.mp4")
    with source.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
        if source == Path(job.video_path) and digest != payload.get("video_sha256"):
            raise PublicationDeliveryError("Проверьте исходный файл Instagram. Контрольная сумма изменилась.")
        saved = payload.get("instagram_copy") or {}
        if saved.get("source_sha256") == digest and saved.get("source") == str(source):
            if (not target.is_symlink() and target.is_file() and 0 < target.stat().st_size <= LIMIT
                    and _digest(target) == saved.get("sha256")):
                return target
        if (payload.get("instagram_upload") or {}).get("creation_id"):
            raise PublicationDeliveryError("Копия Instagram изменилась после загрузки. Проверьте контейнер.")

        duration = _media_duration(source)
        size = _video_dimensions(source)
        audio = _has_audio_stream(source)
        ffmpeg = _resolve_ffmpeg()
        if not duration or not all(size) or not ffmpeg:
            raise PublicationDeliveryError("Не удалось проверить исходное видео Instagram.")
        with tempfile.TemporaryDirectory(dir=source.parent, prefix=".ig-") as folder:
            temp = Path(folder) / "delivery.mp4"
            base = [ffmpeg, "-nostdin", "-v", "error", "-y", "-noautorotate", "-i", str(source),
                    "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1"]
            output = ["-c:a", "copy", "-movflags", "+faststart", str(temp)]

            def run(args):
                subprocess.run(base + args, check=True, capture_output=True, timeout=3600)

            # A padded MP4 or extra tracks may fit without touching either stream.
            run(["-c:v", "copy", *output])
            mode = "remux"
            if temp.stat().st_size > LIMIT:
                mode = "two_pass"
                # Measure the actual compressed audio rather than guessing its bitrate.
                audio_bytes = 0
                if audio:
                    track = Path(folder) / "audio.m4a"
                    run(["-vn", "-c:a", "copy", str(track)])
                    audio_bytes = track.stat().st_size
                video_budget = int(LIMIT * 0.985) - audio_bytes
                for factor in (1.0, 0.95):
                    bitrate = int(video_budget * 8 * factor / duration)
                    if bitrate < 100_000:
                        raise PublicationDeliveryError("Недостаточно места для видео при сохранении звука.")
                    encode = ["-c:v", "libx264", "-preset", "medium", "-threads", "4",
                              "-b:v", str(bitrate), "-fps_mode", "passthrough",
                              "-passlogfile", str(Path(folder) / "x264")]
                    run([*encode, "-pass", "1", "-an", "-f", "null", os.devnull])
                    run([*encode, "-pass", "2", *output])
                    if temp.stat().st_size <= LIMIT:
                        break
            if (not 0 < temp.stat().st_size <= LIMIT or _video_dimensions(temp) != size
                    or abs((_media_duration(temp) or 0) - duration) > 0.15
                    or _has_audio_stream(temp) != audio or _digest(source) != digest):
                raise PublicationDeliveryError("Копия Instagram не прошла проверку размера, видео или звука.")
            info = {"source": str(source), "source_sha256": digest, "sha256": _digest(temp),
                    "bytes": temp.stat().st_size, "mode": mode, "dimensions": list(size)}
            os.replace(temp, target)
            job.payload_json = {**payload, "instagram_copy": info}
            return target
