"""Shared plates, exact dialogue and the hard cut for Discipline's Empty Chair."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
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


def dialogue_lines(script: str) -> list[str]:
    lines = [line.strip() for line in script.splitlines() if line.strip()]
    if len(lines) != 3:
        raise ValueError('Пришлите ровно три реплики Васи, каждую с новой строки.')
    return lines


def initialize(session: dict, script: str = '') -> None:
    session.update(
        state=REVIEW_STATE, selected_project_key='discipline', generation_mode='reference',
        discipline_narrative_mode=MODE, target_languages=['ru'], story_english_requested=False,
        discipline_intro_enabled=False, story_voiceover_text=script,
    )


def speaking_prompt(script: str, language: str) -> str:
    lines = dialogue_lines(script)
    language_name = {'ru': 'Russian', 'en': 'English'}[language]
    return (
        'Use the supplied still as the exact first frame of one continuous vertical 9:16 shot. '
        'Locked-off camera. Keep the drawn Vasya, chair, warm side light and bare room exactly in place. '
        f'He remains seated and speaks directly to camera in conversational {language_name}, with readable mouth '
        'movement and one small natural hand gesture. Start speaking immediately. Leave a short, audible '
        'pause between each of the three exact lines so they can be cut independently. Fit the three lines '
        'into eight seconds. On the final line, begin the last word as '
        'written and stop abruptly in the middle of the word, without slowing down or completing it. '
        'Continue holding the same composition through the end. No exit, darkness, transition, '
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


def phrase_cut_spans(
    script: str, words: list[tuple[str, float, float]],
    *, choose_cut: Callable[[float, float, float], float],
) -> list[tuple[float, float]]:
    """Align authored lines to heard words and cut inside each line's final word."""
    lines = [_speech_words(line) for line in dialogue_lines(script)]
    expected = [word for line in lines for word in line]
    heard = [''.join(_speech_words(word)) for word, _, _ in words]
    error = 'Не удалось найти начало и конец каждой из трёх реплик в дорожке.'
    if not all(lines) or not heard:
        raise ValueError(error)
    if script.rstrip().endswith(('…', '...')) and len(expected[-1]) >= 3:
        heard = [expected[-1] if word.startswith(expected[-1]) else word for word in heard]
    alignment = SequenceMatcher(a=expected, b=heard, autojunk=False)
    matches = {a + i: b + i for a, b, count in alignment.get_matching_blocks() for i in range(count)}
    spans = []
    index = 0
    for line in lines:
        end_index = index + len(line) - 1
        first, last = matches.get(index), matches.get(end_index)
        if first is None or last is None or sum(i in matches for i in range(index, end_index + 1)) < .7 * len(line):
            raise ValueError(error)
        _, word_start, word_end = words[last]
        if word_end - word_start < 2 / FPS:
            raise ValueError(error)
        start = max(0.0, words[first][1] - 0.06, spans[-1][1] if spans else 0.0)
        cut = choose_cut(words[first][1], word_start, word_end)
        if cut <= start:
            raise ValueError(error)
        spans.append((start, cut))
        index = end_index + 1
    return spans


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
    limit = min(clip_duration, voice_duration)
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
        last = min(round(cut * FPS), math.floor(limit * FPS + 0.5))
        if last <= first:
            raise ValueError('Интервалы речи должны идти по порядку.')
        ranges.append((first, last))
        previous_cut = cut
    hold_frames = math.ceil(max(1.5, effect_duration) * FPS)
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
