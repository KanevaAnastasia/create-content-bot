"""Locate the three lines in local media without sending its audio elsewhere."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from . import empty_chair

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WHISPER = ROOT / 'artifacts' / 'models' / 'offline-whisper'


def phrase_spans_for_media(source: Path, language: str, script: str) -> list[tuple[float, float]]:
    whisper = Path(os.environ.get('EMPTY_CHAIR_WHISPER_DIR') or DEFAULT_WHISPER)
    model = whisper / 'ggml-base-q5_1.bin'
    if not model.is_file():
        raise ValueError(f'На этом компьютере нет модели для разметки речи {language.upper()}.')
    env = {**os.environ, 'PYTHONPATH': os.pathsep.join(map(str, (ROOT, whisper / 'lib')))}
    try:
        result = subprocess.run(
            [sys.executable, '-m', 'app.empty_chair_alignment', str(model), str(source), language],
            capture_output=True, text=True, timeout=60, check=True, env=env,
        )
        words = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f'Не удалось локально разметить речь {language.upper()}.') from exc
    return empty_chair.phrase_cut_spans(script, words)


def _words(model_path: str, source: str, language: str) -> list[tuple[str, float, float]]:
    import _pywhispercpp as whisper
    import numpy as np
    from pywhispercpp.model import Model

    from .post_production import _resolve_ffmpeg

    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('FFmpeg is required for local speech alignment')
    pcm = subprocess.check_output([
        ffmpeg, '-v', 'error', '-nostdin', '-i', source, '-vn', '-ac', '1',
        '-ar', '16000', '-f', 'f32le', '-',
    ], timeout=15)
    model = Model(model_path, n_threads=5, context_params={'use_gpu': False}, redirect_whispercpp_logs_to=None)
    segments = model.transcribe(
        np.frombuffer(pcm, dtype='<f4').copy(), language=language, token_timestamps=True,
        no_context=True, print_progress=False, print_realtime=False, print_timestamps=False,
    )
    words = []
    for segment_index, _ in enumerate(segments):
        first_word = True
        for token_index in range(whisper.whisper_full_n_tokens(model._ctx, segment_index)):
            word = whisper.whisper_full_get_token_text(model._ctx, segment_index, token_index)
            if isinstance(word, bytes):
                word = word.decode('utf-8', errors='replace')
            if word.lstrip().startswith('[_') or not any(char.isalnum() for char in word):
                continue
            data = whisper.whisper_full_get_token_data(model._ctx, segment_index, token_index)
            if data.t0 < 0 or data.t1 < data.t0:
                continue
            if first_word or word[0].isspace():
                words.append((word.strip(), data.t0 / 100, data.t1 / 100))
                first_word = False
            else:
                previous, start, end = words[-1]
                words[-1] = (previous + word, start, max(end, data.t1 / 100))
    return words


if __name__ == '__main__':
    print(json.dumps(_words(*sys.argv[1:]), ensure_ascii=False))
