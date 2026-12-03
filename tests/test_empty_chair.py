import asyncio
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import empty_chair
from app.discipline_queue import build_story_session
from app.post_production import _media_duration, _resolve_ffmpeg
from app.project_modes import project_mode_labels

SCRIPT = 'Я только время посмотрю.\nО, мне тут видео прислали.\nУ меня ещё весь…'
EN_SCRIPT = 'I just want to check the time.\nOh, someone sent me a video.\nI still have the whole afterno…'


def test_queue_opens_exact_three_lines_in_discipline_only():
    row = SimpleNamespace(mode=empty_chair.MODE, id='idea', title='Телефон', script=SCRIPT)

    session = build_story_session(row)

    assert empty_chair.LABEL in project_mode_labels('discipline')
    assert empty_chair.LABEL not in project_mode_labels('grandma_kitchen')
    assert session['state'] == empty_chair.REVIEW_STATE
    assert session['target_languages'] == ['ru']
    assert session['story_voiceover_text'] == SCRIPT
    scene = empty_chair.speaking_scene(SCRIPT)
    assert scene['model'] == 'veo3_fast'
    assert scene['speech_by_lang'] == {'ru': SCRIPT}
    assert all(line in scene['video_prompt'] for line in SCRIPT.splitlines())
    assert scene['end_frame_prompt'] == ''


def test_manual_mode_opens_existing_video_review_without_an_image_job(monkeypatch):
    from app import generation_store, scene_media_store, session_store
    from app.constants import STATE_WAITING_SCENE_MEDIA
    from app.handlers import empty_chair_workflow, handlers_media_scene, handlers_state_start
    from app.scene_media_candidates import selected_image_bytes_for_video

    monkeypatch.setattr(handlers_state_start, 'SESSIONS', {})
    monkeypatch.setattr(generation_store, 'ensure_generation_run_for_session', lambda session: None)
    monkeypatch.setattr(scene_media_store, 'persist_image_candidate', lambda *args, **kwargs: None)
    step = AsyncMock()
    monkeypatch.setattr(handlers_media_scene, '_send_next_scene_media_step', step)
    session = {'selected_project_key': 'discipline', handlers_state_start.SERIES_PENDING_RECIPE_SESSION_KEY: SCRIPT}
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))

    asyncio.run(handlers_state_start._handle_waiting_generation_mode_state(
        update, None, chat_id=1, session=session, text=empty_chair.LABEL,
    ))

    restored = session_store._chat_session_cache_payload(session)
    assert restored['state'] == empty_chair.REVIEW_STATE
    assert restored['story_voiceover_text'] == SCRIPT
    step.assert_not_awaited()

    asyncio.run(empty_chair_workflow.handle_review(update, session, 'ОК'))

    step.assert_awaited_once_with(update, session)
    assert session['state'] == STATE_WAITING_SCENE_MEDIA
    assert session['scene_media_substep'] == 'video_prompt'
    scene = session['production']['json_plan'][0]
    assert selected_image_bytes_for_video(scene, kind='start') == empty_chair.START_FRAME.read_bytes()


def test_rejects_text_without_three_lines():
    with pytest.raises(ValueError, match='три реплики'):
        empty_chair.speaking_scene('Одна строка.')


def test_english_review_opens_only_missing_veo_clip(monkeypatch):
    from app.handlers import empty_chair_workflow, handlers_media_scene
    from app.handlers.handlers_state_media import _scene_target_languages
    from app.scene_media_candidates import mark_video_candidate_approved, register_video_candidate

    scene = empty_chair.speaking_scene(SCRIPT)
    candidate = register_video_candidate(scene, language='ru', video_bytes=b'approved russian video')
    mark_video_candidate_approved(scene, 'ru', candidate['candidate_id'])
    session = {
        'state': empty_chair.ENGLISH_STATE, 'story_voiceover_text_en': EN_SCRIPT,
        'production': {'json_plan': [scene]}, 'target_languages': ['ru'], 'image_scene_index': 1,
    }
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    show_media = AsyncMock()
    monkeypatch.setattr(handlers_media_scene, '_send_next_scene_media_step', show_media)

    asyncio.run(empty_chair_workflow.handle_english_review(update, session, 'ОК'))

    assert _scene_target_languages(session, scene) == ['ru', 'en']
    assert session['image_scene_index'] == 0
    assert session['scene_media_language_index'] == 1
    assert session['scene_media_substep'] == 'video_prompt'
    assert scene['speech_by_lang'] == {'ru': SCRIPT, 'en': EN_SCRIPT}
    assert scene['video_prompt_raw_by_lang'] == {'ru': True, 'en': True}
    assert 'conversational English' in scene['video_prompt_by_lang']['en']
    assert all(line in scene['video_prompt_by_lang']['en'] for line in EN_SCRIPT.splitlines())
    assert candidate['approved_for_production'] is True
    assert not scene['video_candidates_by_lang'].get('en')
    show_media.assert_awaited_once_with(update, session)


@pytest.mark.parametrize('use_veo_audio', [False, True])
def test_three_hard_cuts_use_selected_voice_and_repeat_shared_ending(tmp_path, use_veo_audio):
    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        pytest.skip('ffmpeg is required for assembly')

    def create(path, *args):
        subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', *args, str(path)], check=True)

    clip = tmp_path / 'clip.mp4'
    voice = tmp_path / 'voice.wav'
    effect = tmp_path / 'effect.wav'
    end = tmp_path / 'chair.png'
    final = tmp_path / 'final.mp4'
    create(clip, '-f', 'lavfi', '-i', 'color=red:s=90x160:r=24:d=4',
           '-f', 'lavfi', '-i', 'sine=frequency=110:duration=4',
           '-c:v', 'libx264', '-c:a', 'aac')
    create(voice, '-f', 'lavfi', '-i', 'sine=frequency=440:duration=4')
    create(effect, '-f', 'lavfi', '-i', 'sine=frequency=880:duration=0.25')
    create(end, '-f', 'lavfi', '-i', 'color=blue:s=90x160', '-frames:v', '1')

    empty_chair.render_master(
        clip, None if use_veo_audio else voice, effect, end, final,
        phrase_spans=[(0, 0.5), (1, 1.5), (2, 2.5)],
    )

    def sample_video(time):
        return subprocess.check_output([
            ffmpeg, '-v', 'error', '-ss', str(time), '-i', str(final), '-an',
            '-frames:v', '1', '-vf', 'scale=1:1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-',
        ])

    def count_audio_crossings(time):
        import array

        result = subprocess.check_output([
            ffmpeg, '-v', 'error', '-ss', str(time), '-i', str(final), '-vn', '-t', '0.1',
            '-f', 's16le', '-ar', '48000', '-ac', '1', '-',
        ])
        samples = array.array('h', result)
        return sum(a < 0 <= b for a, b in zip(samples, samples[1:]))

    assert _media_duration(final) == pytest.approx(6.0, abs=0.05)
    for onset in (0.5, 2.5, 4.5):
        assert sample_video(onset - 0.05)[0] > 200
        assert sample_video(onset + 0.01)[2] > 200
        assert count_audio_crossings(onset - 0.25) == pytest.approx(11 if use_veo_audio else 44, abs=2)
        assert count_audio_crossings(onset + 0.05) == pytest.approx(88, abs=2)


def test_aligns_each_cut_inside_its_own_last_word():
    script = 'Позвоню маме\nСдам проект\nПоеду на рыба…'
    recognized = [
        ('Позвоню', 0.1, 0.68), ('маме', 0.68, 1.24),
        ('Сдам', 1.46, 1.72), ('проект', 1.72, 2.42),
        ('Поеду', 2.68, 3.19), ('на', 3.19, 3.34), ('рыбалку', 3.34, 3.92),
    ]

    ranges = empty_chair.phrase_cut_spans(script, recognized)

    for (segment_start, cut), first, last in zip(ranges, (0, 2, 4), (1, 3, 6), strict=True):
        assert recognized[first][1] - 0.1 <= segment_start <= recognized[first][1]
        assert recognized[last][1] < cut < recognized[last][2]

    with pytest.raises(ValueError, match='трёх реплик'):
        empty_chair.phrase_cut_spans(script, recognized[:-1])
