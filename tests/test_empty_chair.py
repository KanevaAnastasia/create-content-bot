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

    def inside_word(line_start, word_start, word_end):
        assert line_start < word_start
        return (word_start + word_end) / 2

    ranges = empty_chair.phrase_cut_spans(script, recognized, choose_cut=inside_word)

    for (segment_start, cut), first, last in zip(ranges, (0, 2, 4), (1, 3, 6), strict=True):
        assert recognized[first][1] - 0.1 <= segment_start <= recognized[first][1]
        assert recognized[last][1] < cut < recognized[last][2]

    with pytest.raises(ValueError, match='трёх реплик'):
        empty_chair.phrase_cut_spans(script, recognized[:-1], choose_cut=inside_word)


def test_aligns_cuts_to_voiced_audio_even_if_a_word_timestamp_lands_in_a_pause():
    import numpy as np

    from app.empty_chair_alignment import _cut_on_speech

    rate = 16000
    time = np.arange(6 * rate) / rate
    audio = np.zeros_like(time)
    for start, end in [(0.15, 0.75), (0.87, 1.18), (2.05, 2.64),
                       (2.76, 3.13), (4.39, 4.85), (5.00, 5.29), (5.37, 5.56)]:
        inside = (time >= start) & (time < end)
        audio[inside] = 0.2 * np.sin(2 * np.pi * 180 * time[inside])
    script = 'Call Mom\nProject finished\nI promi…'
    words = [('call', .15, .81), ('mom', .92, 1.39),
             ('project', 2.05, 3.18), ('finished', 3.32, 3.62),
             ('i', 4.39, 4.85), ('promise', 5.00, 5.57)]

    spans = empty_chair.phrase_cut_spans(
        script, words, choose_cut=lambda *bounds: _cut_on_speech(audio, *bounds),
    )

    for (_, cut), (lo, hi) in zip(spans, [(0.92, 1.12), (2.82, 3.05), (5.04, 5.22)], strict=True):
        assert lo <= cut <= hi
        assert cut * empty_chair.FPS == pytest.approx(round(cut * empty_chair.FPS))
    # Speech continues into the estimated word for less than two frames.
    # Do not backtrack through the rest of the line in that case.
    continuous = 0.2 * np.sin(2 * np.pi * 180 * time) * ((time >= .12) & (time < 1.23))
    assert 1.08 <= _cut_on_speech(continuous, 0.1, 1.14, 1.4) < 1.21
    with pytest.raises(ValueError, match='обрыв'):
        _cut_on_speech(np.zeros_like(audio), 0.1, 0.8, 1.5)


def test_subtitles_end_on_each_chair_cut_and_show_only_an_unfinished_word():
    script = 'Позвоню маме\nСдам проект\nЯ обеща…'
    words = [('позвоню', .12, .8), ('маме', .83, 1.7), ('сдам', 2.15, 2.62),
             ('проект', 3.62, 3.81), ('я', 4.2, 4.45), ('обещаю', 4.50, 5.7)]
    spans = [(0, 1.5), (2, 3.5), (4, 5.5)]
    timings = empty_chair.subtitle_word_timings(script, words, spans, recover_word_start=lambda cut: cut - .25)
    cues = empty_chair.subtitle_cues(timings, spans, 1.858)

    assert [cue['text'] for cue in cues] == ['Позвоню', 'Позвоню ма…', 'Сдам', 'Сдам про…', 'Я', 'Я обе…']
    assert [cue['visible_word_count'] for cue in cues] == [1, 2] * 3
    assert all(cue['word_synced'] for cue in cues)
    for cue, end in zip(cues[1::2], (1.5, 4.875, 8.25), strict=True):
        assert end - 1 / 24 < cue['end_sec'] < end
    assert cues[0]['start_sec'] == pytest.approx(.12)
    assert cues[1]['start_sec'] == pytest.approx(.83)
    assert cues[3]['start_sec'] == pytest.approx(4.625)


def test_4k_master_uses_shared_upscaler_and_word_subtitle_renderer(tmp_path, monkeypatch):
    from app import post_production

    def upscale(**kwargs):
        assert kwargs['target_width'] == 2160 and kwargs['target_height'] == 3840
        assert kwargs['fps'] == empty_chair.FPS
        kwargs['dest_path'].write_bytes(b'upscaled')

    def render(**kwargs):
        assert kwargs['clean_path'].read_bytes() == b'upscaled'
        ass = kwargs['subtitles_path'].read_text()
        assert r'\fnZyruaCitrus' in ass
        assert r'\pos(1080,3110)' in ass
        assert kwargs['music_path'] is None
        kwargs['dest_path'].write_bytes(b'upscaled and subtitled')

    monkeypatch.setattr(post_production, '_resolve_ffmpeg', lambda: 'ffmpeg')
    monkeypatch.setattr(post_production, '_media_duration', lambda path: 1.858)
    monkeypatch.setattr(post_production, '_upscale_master_to_4k', upscale)
    monkeypatch.setattr(post_production, '_render_subtitled_music_master', render)
    output = tmp_path / 'final.mp4'
    upscaled = tmp_path / 'upscaled.mp4'
    empty_chair.render_delivery_master(
        tmp_path / 'source.mp4', output,
        word_timings=[[('Мо…', .3, .5)], [('Про…', 2.3, 2.5)], [('Да…', 4.3, 4.5)]],
        phrase_spans=[(0, .5), (2, 2.5), (4, 4.5)], effect=empty_chair.EFFECT, upscaled_output=upscaled,
    )
    assert output.read_bytes() == b'upscaled and subtitled'
    assert upscaled.read_bytes() == b'upscaled'


def test_delivered_4k_masters_open_description_approval_without_finishing_run(monkeypatch, tmp_path):
    from app import artifact_store, session_store
    from app.handlers import empty_chair_workflow, handlers_state_media

    start_approval = AsyncMock()
    monkeypatch.setattr(handlers_state_media, '_start_reference_description_approval', start_approval)
    monkeypatch.setattr(session_store, 'save_session_if_possible', lambda *args: None)
    persisted = []
    monkeypatch.setattr(artifact_store, 'persist_generation_artifact',
                        lambda session, **artifact: persisted.append(artifact) or 'artifact')
    session = {'state': empty_chair.AUDIO_STATE, 'target_languages': ['ru', 'en']}
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=1), message=SimpleNamespace(reply_document=AsyncMock()))
    outputs = {lang: empty_chair.final_build_paths(tmp_path, lang) for lang in ('ru', 'en')}
    for builds in outputs.values():
        for output in builds.values():
            output.write_bytes(b'video')

    asyncio.run(empty_chair_workflow.finish_delivery(update, session, outputs))

    start_approval.assert_awaited_once_with(update, session)
    assert update.message.reply_document.await_count == 2
    assert session[empty_chair_workflow.DELIVERED_KEY] == ['ru', 'en']
    assert {(a['language'], a['artifact_type']) for a in persisted} == {
        (lang, kind) for lang in ('ru', 'en') for kind in
        ('final_clean', 'final_upscaled_4k', 'final_subtitled_music', empty_chair.MASTER_ARTIFACT)
    }
    assert all(a['payload']['subtitles_burned'] and a['payload']['height'] == 3840
               for a in persisted if a['artifact_type'] == empty_chair.MASTER_ARTIFACT)


def test_descriptions_get_the_empty_chair_format_and_both_approved_scripts(monkeypatch):
    from app import reference_publication_copy as publication
    from app.reference_generation import STATE_WAITING_REFERENCE_DESCRIPTION_APPROVAL

    copy = {field: 'Я ещё успею…' for field in publication.FIELDS}

    def generate(**options):
        assert SCRIPT in options['video_prompt'] and EN_SCRIPT in options['video_prompt']
        assert '«Я ещё успею»' in options['editorial_direction']
        return copy

    monkeypatch.setattr(publication, 'generate_copy', generate)
    monkeypatch.setattr(publication, 'save_bot_publication_copy', lambda *args: 'draft')
    send = AsyncMock()
    monkeypatch.setattr(publication, 'send_copy', send)
    session = {'discipline_narrative_mode': empty_chair.MODE, 'story_voiceover_text': SCRIPT,
               'story_voiceover_text_en': EN_SCRIPT}
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))

    asyncio.run(publication.prepare_copy(update, session))

    assert session['state'] == STATE_WAITING_REFERENCE_DESCRIPTION_APPROVAL
    assert session[publication.COPY_KEY]['copy'] == copy
    assert session['reference_description_approved'] is False
    send.assert_awaited_once_with(update, session)
