"""Narration-free production settings for a queued Day Story storyboard."""

import re

SILENT_KEY = 'day_story_silent'
MUSIC_KEY = 'day_story_music'
FOLEY_KEY = 'day_story_foley'
END_TITLE_STATE = 'waiting_day_story_end_title'
END_TITLE_LAYOUT_KEY = 'day_story_end_title_layout'
END_TITLE_APPROVED_KEY = 'day_story_end_title_approved'
END_TITLE = 'Уже не сегодня'
END_TITLE_ANCHORS = {'center': 0.48, 'lower': 0.74}


def write_foley_stem(path, timeline, intro_duration):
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
    if not events and not music:
        return False
    inner_boss_mix.score(
        path, (), duration=cursor, intro_duration=intro_duration,
        silence=(cursor, cursor), include_music=music, events=events,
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


def end_title_scene(layout):
    return {
        'end_title_by_lang': {'ru': END_TITLE},
        'end_title_duration_sec': 2.0,
        'end_title_style': {
            'uppercase': False,
            'font_name': 'DejaVu Sans',
            'font_size_ratio': 0.042,
            'vertical_anchor_ratio': END_TITLE_ANCHORS[layout],
            'title_color': '#fff7e8',
            'scale_x_ru': 100,
            'tracking': 1.0,
            'outline': 1.0,
            'shadow': 1.0,
        },
    }
