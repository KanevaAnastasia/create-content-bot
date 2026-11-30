"""Narration-free production settings for a queued Day Story storyboard."""

import re
import subprocess
import tempfile
import uuid
import wave
from pathlib import Path

SILENT_KEY = 'day_story_silent'
MUSIC_KEY = 'day_story_music'
FOLEY_KEY = 'day_story_foley'
END_TITLE_STATE = 'waiting_day_story_end_title'
END_TITLE_LAYOUT_KEY = 'day_story_end_title_layout'
END_TITLE_APPROVED_KEY = 'day_story_end_title_approved'
END_TITLE = 'Уже не сегодня'
END_TITLE_ANCHORS = {'center': 0.48, 'lower': 0.74}


def write_foley_stem(path, timeline, intro_duration, *, closing_cue=None, closing_audio_path=None):
    """Place post-production cues on the measured, conformed scene timeline."""
    from . import inner_boss_mix

    events = []
    cursor = intro_duration
    music = False
    for scene, length in timeline:
        if scene.get(SILENT_KEY):
            music = music or bool(scene.get(MUSIC_KEY))
            for cue, fraction, seconds in scene.get(FOLEY_KEY) or ():
                offset = fraction * length
                duration = min(seconds, length - offset)
                if duration > 0:
                    events.append((cue, cursor + offset, duration))
        cursor += length
    if not events and not music and not (closing_cue and closing_audio_path):
        return False
    speech = None
    if closing_cue and closing_audio_path:
        with wave.open(str(closing_audio_path), 'rb') as audio:
            speech = closing_cue['start_sec'], audio.readframes(audio.getnframes())
    inner_boss_mix.score(
        path, (), duration=cursor, intro_duration=intro_duration,
        silence=(closing_cue['start_sec'] - 0.2, cursor) if speech else (cursor, cursor),
        include_music=music, events=events, speech=speech,
    )
    return True


def visual_beats(source):
    actions = re.findall(r'^\d+\. (\d{2}:\d{2}\. [^\n]+)', source, re.MULTILINE)
    if not actions:
        raise ValueError('В сценарии нужны пронумерованные сцены с временем на часах.')
    start = 0
    beats = []
    for number, action in enumerate(actions, 1):
        duration = 7 if number == len(actions) else 5
        beats.append({'beat': number, 'start_sec': start, 'end_sec': start + duration, 'narration_excerpt': action})
        start += duration
    return beats


def end_title_scene(layout, *, spoken=False, approved_style=None):
    if spoken and isinstance(approved_style, dict) and approved_style.get('editorial_style_id'):
        style = {**approved_style, 'closing_caption': True, 'uppercase': False}
    else:
        style = {
            'uppercase': False,
            'font_name': 'DejaVu Sans',
            'font_size_ratio': 0.031 if spoken else 0.042,
            'vertical_anchor_ratio': 0.81 if spoken and layout == 'lower' else END_TITLE_ANCHORS[layout],
            'title_color': '#ffffff' if spoken else '#fff7e8',
            'scale_x_ru': 100,
            'tracking': 1.0,
            'outline': 1.0,
            'shadow': 1.0,
        }
    return {
        'end_title_by_lang': {'ru': END_TITLE},
        'end_title_duration_sec': 2.0,
        'end_title_style': style,
    }


def prepare_end_caption_audio(run_id):
    """Reuse the exact closing line if title approval or the final queue is retried."""
    from .ai_approval_service import _resolve_ffmpeg
    from .discipline_modes import MALE_VOICE_ID
    from .elevenlabs_tts import generate_elevenlabs_speech
    from .inner_boss_mix import SAMPLE_RATE

    target = Path.cwd() / 'artifacts' / 'day_story_audio' / str(uuid.UUID(str(run_id))) / 'closing-line.wav'
    if target.is_file():
        return str(target)
    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('ffmpeg is not available')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        decoded = Path(folder) / 'decoded.wav'
        result = generate_elevenlabs_speech(END_TITLE, voice_id=MALE_VOICE_ID, language_code='ru')
        trim = 'silenceremove=start_periods=1:start_duration=0.035:start_threshold=-48dB'
        subprocess.run([ffmpeg, '-loglevel', 'error', '-i', 'pipe:0', '-af', f'{trim},areverse,{trim},areverse',
                        '-ac', '1', '-ar', str(SAMPLE_RATE), str(decoded)],
                       input=result.audio_bytes, capture_output=True, check=True, timeout=30)
        with wave.open(str(decoded), 'rb') as audio:
            duration = audio.getnframes() / audio.getframerate()
        if duration <= 0:
            raise RuntimeError('В озвучке финальной реплики нет звука.')
        if duration > 1.85:
            fitted = Path(folder) / 'fitted.wav'
            subprocess.run([ffmpeg, '-loglevel', 'error', '-i', str(decoded), '-af', f'atempo={duration / 1.8:.5f}', str(fitted)],
                           capture_output=True, check=True, timeout=30)
            decoded = fitted
        decoded.replace(target)
    return str(target)
