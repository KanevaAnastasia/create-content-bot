"""Shared plates, exact dialogue and the hard cut for Discipline's Empty Chair."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterator
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory

MODE = 'empty_chair'
LABEL = 'Пустой стул'
REVIEW_STATE = 'waiting_empty_chair_review'
ENGLISH_STATE = 'waiting_empty_chair_english'
AUDIO_STATE = 'waiting_empty_chair_audio'
MASTER_ARTIFACT = 'empty_chair_master'
ASSETS = Path(__file__).resolve().parents[1] / 'assets' / 'story' / 'empty_chair'
START_FRAME = ASSETS / 'vasya-v2.png'
END_FRAME = ASSETS / 'chair-v2.png'
OUTPUT = ASSETS.parents[2] / 'artifacts' / 'empty-chair'
EFFECT = OUTPUT / 'cut-effect.wav'
VEO_DURATION = 8
FPS = 24
FINAL_WIDTH = 2160
FINAL_HEIGHT = 3840
FINAL_VARIANT_LABELS = {
    'clean': 'Чистый монтаж',
    'upscaled_4k': '4K',
    'subtitled_music': '4K с субтитрами по словам',
}
WordTiming = tuple[str, float, float]


def dialogue_lines(script: str) -> list[str]:
    lines = [line.strip() for line in script.splitlines() if line.strip()]
    if len(lines) != 3:
        raise ValueError('Пришлите ровно три реплики Васи, каждую с новой строки.')
    return lines


def final_build_paths(directory: Path, language: str) -> dict[str, Path]:
    return {
        'clean': directory / f'final-{language}-clean.mp4',
        'upscaled_4k': directory / f'final-{language}-4k.mp4',
        'subtitled_music': directory / f'final-{language}-4k-word-synced.mp4',
    }


def initialize(session: dict, script: str = '') -> None:
    session.update(
        state=REVIEW_STATE, selected_project_key='discipline', generation_mode='reference',
        discipline_narrative_mode=MODE, target_languages=['ru'], story_english_requested=False,
        discipline_intro_enabled=False, story_voiceover_text=script,
    )


def speaking_prompt(script: str, language: str) -> str:
    from .camera_moves import CAMERA_MOVES

    lines = dialogue_lines(script)
    language_name = {'ru': 'Russian', 'en': 'English'}[language]
    return (
        'Use the supplied still as the exact first frame of one continuous vertical 9:16 shot. '
        f"{CAMERA_MOVES['stationary_handheld'].command} Keep the drawn Vasya, chair, warm side light and bare room in place. "
        f'He remains seated and speaks directly to camera in conversational {language_name}, with readable mouth '
        'movement and one small natural hand gesture. Start speaking immediately. Leave a short, audible '
        'pause between each of the three exact lines so they can be cut independently. Fit the three lines '
        'into eight seconds. On the final line, begin the last word as '
        'written and stop abruptly in the middle of the word, without slowing down or completing it. '
        'Settle back to the exact opening composition at the end for the match cut to the empty chair. No exit, darkness, transition, '
        'music, captions or other voices. Speak only these exact three lines, in order:\n'
        + '\n'.join(f'«{line}»' for line in lines)
    )


def speaking_scene(script: str) -> dict:
    prompt = speaking_prompt(script, 'ru')
    return {
        'scene': 1, 'generation_mode': 'reference', 'discipline_narrative_mode': MODE,
        'model': 'veo3_fast', 'duration_sec': VEO_DURATION, 'aspect_ratio': '9:16',
        'characters': ['vasily'], 'text': script, 'speech_by_lang': {'ru': script},
        'action': 'Вася сидит на стуле и говорит прямо в камеру.', 'voice_needed': True,
        'start_frame_prompt': 'Общий кадр с Васей на стуле.', 'end_frame_prompt': '',
        'video_prompt': prompt, 'video_prompt_by_lang': {'ru': prompt},
        'video_prompt_raw_by_lang': {'ru': True},
    }


def save_effect(audio: Path, destination: Path) -> None:
    from .post_production import _media_duration, _resolve_ffmpeg, _run_ffmpeg

    duration = _media_duration(audio)
    if not duration:
        raise ValueError('Не удалось прочитать длительность звука склейки.')
    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('FFmpeg is required for audio conversion')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temp:
        converted = Path(temp) / 'effect.wav'
        _run_ffmpeg([ffmpeg, '-v', 'error', '-i', str(audio), '-map', '0:a:0',
                     '-ar', '48000', '-ac', '2', str(converted)], stage='empty_chair_effect')
        converted.replace(destination)


def _speech_words(text: str) -> list[str]:
    text = text.casefold().replace('ё', 'е').replace('’', "'")
    return [word.replace("'", '') for word in re.findall(r"[^\W_]+(?:'[^\W_]+)*", text)]


def _match_dialogue(script: str, words: list[WordTiming]) -> Iterator[list[tuple[str, WordTiming]]]:
    lines = [re.findall(r"[^\W_]+(?:['’][^\W_]+)*[.,!?…;:]*", line) for line in dialogue_lines(script)]
    expected = [''.join(_speech_words(word)) for line in lines for word in line]
    heard = [''.join(_speech_words(word)) for word, _, _ in words]
    error = 'Не удалось найти начало и конец каждой из трёх реплик в дорожке.'
    if not all(lines) or not heard:
        raise ValueError(error)
    if script.rstrip().endswith(('…', '...')) and len(expected[-1]) >= 3:
        heard = [expected[-1] if word.startswith(expected[-1]) else word for word in heard]
    alignment = SequenceMatcher(a=expected, b=heard, autojunk=False)
    matches = {a + i: b + i for a, b, count in alignment.get_matching_blocks() for i in range(count)}
    index = 0
    for line in lines:
        end_index = index + len(line) - 1
        first, last = matches.get(index), matches.get(end_index)
        if first is None or last is None or sum(i in matches for i in range(index, end_index + 1)) < .7 * len(line):
            raise ValueError(error)
        yield [(token, words[matches[i]]) for i, token in enumerate(line, start=index) if i in matches]
        index = end_index + 1


def phrase_cut_spans(
    script: str, words: list[WordTiming],
    *, choose_cut: Callable[[float, float, float], float],
) -> list[tuple[float, float]]:
    """Align authored lines to heard words and cut inside each line's final word."""
    spans = []
    error = 'Не удалось найти начало и конец каждой из трёх реплик в дорожке.'
    for line in _match_dialogue(script, words):
        _, line_start, _ = line[0][1]
        _, word_start, word_end = line[-1][1]
        if word_end - word_start < 2 / FPS:
            raise ValueError(error)
        start = max(0.0, line_start - 0.06, spans[-1][1] if spans else 0.0)
        cut = choose_cut(line_start, word_start, word_end)
        if cut <= start:
            raise ValueError(error)
        spans.append((start, cut))
    return spans


def _speech_frame_ranges(phrase_spans: list[tuple[float, float]], limit: float = math.inf) -> list[tuple[int, int]]:
    if len(phrase_spans) != 3:
        raise ValueError('Для сборки нужны три интервала речи.')
    ranges = []
    previous_cut = 0.0
    for start, cut in phrase_spans:
        if not (0 <= start < cut <= limit + 0.5 / FPS):
            raise ValueError('Интервал речи выходит за границы клипа или дорожки.')
        if start < previous_cut:
            raise ValueError('Интервалы речи не должны пересекаться.')
        first = max(math.floor(start * FPS), ranges[-1][1] if ranges else 0)
        last = round(cut * FPS)
        if math.isfinite(limit):
            last = min(last, math.floor(limit * FPS + 0.5))
        if last <= first:
            raise ValueError('Интервалы речи должны идти по порядку.')
        ranges.append((first, last))
        previous_cut = cut
    return ranges


def _chair_frames(effect_duration: float) -> int:
    return math.ceil(max(1.5, effect_duration) * FPS)


def subtitle_word_timings(
    script: str, words: list[WordTiming], phrase_spans: list[tuple[float, float]],
    *, recover_word_start: Callable[[float], float],
    recover_line_start: Callable[[float, float], float] | None = None,
) -> list[list[WordTiming]]:
    timings = []
    for line, (first, last) in zip(_match_dialogue(script, words), _speech_frame_ranges(phrase_spans), strict=True):
        start, cut = first / FPS, last / FPS
        first_word = line[0][1][1]
        last_word = line[-1][1][1]
        audible_first = max(first_word, recover_line_start(start, cut)) if recover_line_start else first_word
        audible_last = recover_word_start(cut) if last_word >= cut - 1 / FPS else last_word
        if len(line) == 1:
            audible_first = audible_last = max(start, min(audible_first, audible_last))
        if audible_first > audible_last or audible_last >= cut:
            raise ValueError('Не удалось определить моменты появления слов перед склейкой.')
        scale = (audible_last - audible_first) / (last_word - first_word) if last_word > first_word else 1
        starts = [max(start, audible_first + (word_start - first_word) * scale) for _, (_, word_start, _) in line]
        tokens = [token for token, _ in line]
        unfinished = tokens[-1].rstrip('.!?…,;:')
        length = len(unfinished)
        tokens[-1] = unfinished[:min(length - 1, math.ceil(length / 2))] + '…'
        timings.append([(token, lo, hi) for token, lo, hi in zip(tokens, starts, [*starts[1:], cut], strict=True)
                        if lo < hi])
    return timings


def subtitle_cues(
    word_timings: list[list[WordTiming]], phrase_spans: list[tuple[float, float]], effect_duration: float,
) -> list[dict]:
    from .post_production import build_word_synced_subtitle_cues

    cues = []
    frame = 0
    for line, (first, last) in zip(word_timings, _speech_frame_ranges(phrase_spans), strict=True):
        end = frame + last - first
        # ASS rounds to centiseconds. End the last cue just ahead of the exact frame boundary.
        end_sec = (end - .25) / FPS
        offset = (frame - first) / FPS
        shifted = [(word, max(frame / FPS, start + offset), min(end_sec, stop + offset))
                   for word, start, stop in line]
        cues.extend(build_word_synced_subtitle_cues(shifted, window_end_sec=end_sec,
                                                   timing_source='video_audio_transcription'))
        frame = end + _chair_frames(effect_duration)
    return cues


def render_delivery_master(
    source: Path, output: Path, *, word_timings: list[list[WordTiming]],
    phrase_spans: list[tuple[float, float]], effect: Path, upscaled_output: Path | None = None,
) -> None:
    from .post_production import (
        _media_duration, _render_subtitled_music_master, _resolve_ffmpeg, _upscale_master_to_4k,
        _write_burned_subtitle_ass,
    )

    ffmpeg = _resolve_ffmpeg()
    duration = _media_duration(effect)
    if not ffmpeg or not duration:
        raise ValueError('Не удалось подготовить звук и инструменты для финального монтажа.')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        subtitles = Path(temp) / 'speech.ass'
        upscaled = Path(temp) / 'upscaled.mp4'
        master = Path(temp) / 'master.mp4'
        _write_burned_subtitle_ass(subtitles, subtitle_cues(word_timings, phrase_spans, duration),
                                   video_width=FINAL_WIDTH, video_height=FINAL_HEIGHT)
        _upscale_master_to_4k(ffmpeg=ffmpeg, src_path=source, dest_path=upscaled, fps=FPS,
                              target_width=FINAL_WIDTH, target_height=FINAL_HEIGHT)
        _render_subtitled_music_master(ffmpeg=ffmpeg, clean_path=upscaled, subtitles_path=subtitles,
                                       music_path=None, music_volume=0.0, dest_path=master)
        if upscaled_output is not None:
            upscaled.replace(upscaled_output)
        master.replace(output)


def render_master(
    clip: Path, voice: Path | None, effect: Path, end_frame: Path, output: Path,
    *, phrase_spans: list[tuple[float, float]],
) -> None:
    from .post_production import _media_duration, _resolve_ffmpeg, _run_ffmpeg

    clip_duration = _media_duration(clip)
    voice_duration = _media_duration(voice) if voice else clip_duration
    effect_duration = _media_duration(effect)
    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('FFmpeg is required for Empty Chair assembly')
    if not voice_duration or not clip_duration or not effect_duration:
        raise ValueError('Не удалось прочитать видео или аудио.')
    ranges = _speech_frame_ranges(phrase_spans, min(clip_duration, voice_duration))
    hold_frames = _chair_frames(effect_duration)
    samples_per_frame = 48000 // FPS
    picture = ('scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,'
               'setsar=1,format=yuv420p')
    sound = 'aformat=sample_rates=48000:channel_layouts=stereo,asetpts=PTS-STARTPTS'
    voice_stream = '3:a' if voice else '0:a'
    filters = [
        f'[0:v]fps={FPS},{picture},split=3[v0][v1][v2]',
        f'[2:v]fps={FPS},{picture},trim=end_frame={hold_frames},setpts=PTS-STARTPTS,split=3[c0][c1][c2]',
        f'[{voice_stream}]{sound},apad,asplit=3[a0][a1][a2]',
        f'[1:a]{sound},apad,atrim=end_sample={hold_frames * samples_per_frame},asplit=3[e0][e1][e2]',
    ]
    sequence = []
    for index, (first, last) in enumerate(ranges):
        filters.extend([
            f'[v{index}]trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS[s{index}]',
            f'[a{index}]atrim=start_sample={first * samples_per_frame}:'
            f'end_sample={last * samples_per_frame},asetpts=PTS-STARTPTS[r{index}]',
        ])
        sequence.append(f'[s{index}][r{index}][c{index}][e{index}]')
    filters.append(''.join(sequence) + 'concat=n=6:v=1:a=1[v][a]')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        temporary = Path(temp) / 'master.mp4'
        _run_ffmpeg([
            ffmpeg, '-v', 'error', '-i', str(clip), '-i', str(effect),
            '-loop', '1', '-framerate', str(FPS), '-i', str(end_frame),
            *(['-i', str(voice)] if voice else []),
            '-filter_complex', ';'.join(filters), '-map', '[v]', '-map', '[a]', '-r', str(FPS),
            '-c:v', 'libx264', '-crf', '18', '-preset', 'fast', '-c:a', 'aac', '-b:a', '192k',
            '-movflags', '+faststart', str(temporary),
        ], stage='empty_chair_master')
        temporary.replace(output)
