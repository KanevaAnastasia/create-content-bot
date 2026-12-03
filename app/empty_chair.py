"""Shared plates, exact dialogue and the hard cut for Discipline's Empty Chair."""

from __future__ import annotations

import math
from pathlib import Path
from tempfile import TemporaryDirectory

MODE = 'empty_chair'
LABEL = 'Пустой стул'
REVIEW_STATE = 'waiting_empty_chair_review'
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


def speaking_scene(script: str) -> dict:
    lines = dialogue_lines(script)
    prompt = (
        'Use the supplied still as the exact first frame of one continuous vertical 9:16 shot. '
        'Locked-off camera. Keep the drawn Vasya, chair, warm side light and bare room exactly in place. '
        'He remains seated and speaks directly to camera in conversational Russian, with readable mouth '
        'movement and one small natural hand gesture. Start speaking immediately, with short natural '
        'pauses. Fit these three lines into eight seconds. On the final line, begin the last word as '
        'written and stop abruptly in the middle of the word, without slowing down or completing it. '
        'Continue holding the same composition through the end. No exit, darkness, transition, '
        'music, captions or other voices. Speak only these exact three lines, in order:\n'
        + '\n'.join(f'«{line}»' for line in lines)
    )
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


def render_master(clip: Path, voice: Path, effect: Path, end_frame: Path, output: Path) -> None:
    from .post_production import _media_duration, _resolve_ffmpeg, _run_ffmpeg

    voice_duration = _media_duration(voice)
    clip_duration = _media_duration(clip)
    effect_duration = _media_duration(effect)
    if not voice_duration or not clip_duration or not effect_duration:
        raise ValueError('Не удалось прочитать видео или аудио.')
    clip_frames = round(clip_duration * FPS)
    if round(voice_duration * FPS) > clip_frames:
        raise ValueError(f'Дорожка речи длиннее плана Veo ({clip_duration:g} с). Обрежьте её на обрыве фразы.')
    cut = min(math.ceil(voice_duration * FPS), clip_frames) / FPS
    hold = math.ceil(max(1.5, effect_duration) * FPS) / FPS
    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('FFmpeg is required for Empty Chair assembly')

    picture = ('scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,'
               'setsar=1,format=yuv420p')
    sound = 'aformat=sample_rates=48000:channel_layouts=stereo,asetpts=PTS-STARTPTS'
    filters = (
        f'[0:v]fps={FPS},{picture},trim=duration={cut:.9f},setpts=PTS-STARTPTS[speaking];'
        f'[3:v]fps={FPS},{picture},trim=duration={hold:.9f},setpts=PTS-STARTPTS[chair];'
        '[speaking][chair]concat=n=2:v=1:a=0[v];'
        f'[1:a]{sound},apad,atrim=duration={cut:.9f}[voice];'
        f'[2:a]{sound},apad,atrim=duration={hold:.9f}[effect];'
        '[voice][effect]concat=n=2:v=0:a=1[a]'
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        temporary = Path(temp) / 'master.mp4'
        _run_ffmpeg([
            ffmpeg, '-v', 'error', '-i', str(clip), '-i', str(voice), '-i', str(effect),
            '-loop', '1', '-framerate', str(FPS), '-i', str(end_frame),
            '-filter_complex', filters, '-map', '[v]', '-map', '[a]', '-r', str(FPS),
            '-c:v', 'libx264', '-crf', '18', '-preset', 'fast', '-c:a', 'aac', '-b:a', '192k',
            '-movflags', '+faststart', str(temporary),
        ], stage='empty_chair_master')
        temporary.replace(output)
