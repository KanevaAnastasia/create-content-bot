"""Locate the three lines in local media without sending its audio elsewhere."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import subprocess
import sys

from . import empty_chair

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WHISPER = ROOT / 'artifacts' / 'models' / 'offline-whisper'
SAMPLE_RATE = 16000


def phrase_spans_for_media(source: Path, language: str, script: str) -> list[tuple[float, float]]:
    whisper = Path(os.environ.get('EMPTY_CHAIR_WHISPER_DIR') or DEFAULT_WHISPER)
    model = whisper / 'ggml-base-q5_1.bin'
    if not model.is_file():
        raise ValueError(f'На этом компьютере нет модели для разметки речи {language.upper()}.')
    env = {**os.environ, 'PYTHONPATH': os.pathsep.join(map(str, (ROOT, whisper / 'lib')))}
    try:
        result = subprocess.run(
            [sys.executable, '-m', 'app.empty_chair_alignment', str(model), str(source), language],
            input=script, capture_output=True, text=True, timeout=60, check=True, env=env,
        )
        aligned = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f'Не удалось локально разметить речь {language.upper()}.') from exc
    if 'error' in aligned:
        raise ValueError(aligned['error'])
    return [tuple(span) for span in aligned['spans']]


def _cut_on_speech(samples, line_start: float, word_start: float, word_end: float) -> float:
    import numpy as np

    fps = empty_chair.FPS
    error = 'Не удалось найти обрыв внутри слышимого слова в каждой из трёх реплик.'
    half_window = round(0.018 * SAMPLE_RATE)
    # Whisper can assign the final word part of the silence before the next line.
    # Look back within this line for the last sustained speech around that word.
    search_start = max(line_start, word_start - 0.75, half_window / SAMPLE_RATE)
    search_end = min(word_end, (len(samples) - half_window) / SAMPLE_RATE)
    energy = {}
    for frame in range(math.ceil(search_start * fps), math.floor(search_end * fps) + 1):
        at = round(frame * SAMPLE_RATE / fps)
        before = samples[at - half_window:at]
        after = samples[at:at + half_window]
        energy[frame] = min(np.mean(before ** 2), np.mean(after ** 2))
    if not energy:
        raise ValueError(error)
    floor = max(1e-6, max(energy.values()) / 16)
    active = [frame for frame, power in energy.items() if power >= floor]
    if not active:
        raise ValueError(error)
    last = active[-1]
    if last / fps >= word_start - 1 / fps:
        first = math.ceil(max(line_start, word_start - min(0.08, (word_end - word_start) / 3)) * fps)
    else:
        # A long gap before the alignment's end can shift the entire word.
        # Recover just the last continuous stretch of speech in this line.
        first = last
        for frame in reversed(active[:-1]):
            if first - frame > 2:
                break
            first = frame
    choices = [frame for frame in active if first <= frame < last]
    if not choices:
        raise ValueError(error)
    target = first + 0.45 * (last - first)
    return min(choices, key=lambda frame: abs(frame - target)) / fps


def _align(model_path: str, source: str, language: str, script: str) -> list[tuple[float, float]]:
    import _pywhispercpp as whisper
    import numpy as np
    from pywhispercpp.model import Model

    from .post_production import _resolve_ffmpeg

    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('FFmpeg is required for local speech alignment')
    pcm = subprocess.check_output([
        ffmpeg, '-v', 'error', '-nostdin', '-i', source, '-vn', '-ac', '1',
        '-ar', str(SAMPLE_RATE), '-f', 'f32le', '-',
    ], timeout=15)
    samples = np.frombuffer(pcm, dtype='<f4').copy()
    model = Model(model_path, n_threads=5, context_params={'use_gpu': False}, redirect_whispercpp_logs_to=None)
    segments = model.transcribe(
        samples, language=language, token_timestamps=True,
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
    return empty_chair.phrase_cut_spans(
        script, words, choose_cut=lambda *bounds: _cut_on_speech(samples, *bounds),
    )


if __name__ == '__main__':
    try:
        result = {'spans': _align(*sys.argv[1:], sys.stdin.read())}
    except ValueError as exc:
        result = {'error': str(exc)}
    print(json.dumps(result, ensure_ascii=False))
