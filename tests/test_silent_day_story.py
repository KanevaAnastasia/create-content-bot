import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.discipline_queue import build_story_session
from app.handlers import handlers_state_scene as scene, handlers_state_start as start


def test_silent_letter_story_selects_style_and_builds_pictures_without_narration(monkeypatch):
    row = SimpleNamespace(id='letter', title='Уже не сегодня', mode='day_story', script='', review_plan='',
                          direction='1. 13:00. Вася открывает форму письма.\n2. 20:00. Вася закрывает ноутбук.')
    session = build_story_session(row)
    assert session['state'] == start.STATE_WAITING_STORY_STYLE_CHOICE
    assert session['day_story_silent'] is True
    assert session['story_english_requested'] is False
    write_narration = AsyncMock()
    prepare_plan = AsyncMock(return_value=True)
    monkeypatch.setattr(start, '_start_initial_story_voiceover', write_narration)
    monkeypatch.setattr(start, 'SESSIONS', {})
    monkeypatch.setattr(scene, '_approve_story_audio_and_build_scenes', prepare_plan)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    assert asyncio.run(start._handle_waiting_story_style_choice_state(
        update, None, chat_id=7, session=session, text='Живописная сказка'))
    prepare_plan.assert_awaited_once()
    write_narration.assert_not_awaited()


def test_silent_visual_beats_and_end_title_only_cover_the_intended_time():
    from app.day_story_silent import visual_beats, end_title_scene
    from app.post_production import _build_end_title_cue

    beats = visual_beats('1. 13:00. Открытое письмо.\n2. 20:00. Закрывает ноутбук.')
    assert len(beats) == 2 and beats[0]['start_sec'] == 0 and beats[1]['start_sec'] == beats[0]['end_sec']
    cue, _ = _build_end_title_cue(end_title_scene('lower'), language='ru', start_sec=27, end_sec=34)
    assert cue['text'] == 'Уже не сегодня'
    assert (cue['start_sec'], cue['end_sec']) == (32, 34)
    assert cue['vertical_anchor_ratio'] > 0.5


def test_approved_clips_wait_for_end_title_before_final_queue(monkeypatch):
    from unittest.mock import Mock
    from app.day_story_silent import END_TITLE_STATE
    from app.handlers import handlers_state_media as media

    show_title = AsyncMock()
    queue = Mock(return_value={'run_id': 'test', 'languages': ['ru'], 'variants': ['clean']})
    monkeypatch.setattr(media, '_show_day_story_end_title', show_title)
    monkeypatch.setattr(media, 'queue_final_builds_for_session', queue)
    monkeypatch.setattr(media, 'estimated_session_total_media_cost', lambda _session: 0)
    monkeypatch.setattr(media, '_mirror_story_visual_track_for_english', lambda *_args: 0)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()), effective_chat=SimpleNamespace(id=7))
    shots = [{'scene': 1}, {'scene': 2}]
    session = {'day_story_silent': True, 'production': {'json_plan': shots}}

    asyncio.run(media._finish_scene_media_production(update, session))
    assert session['state'] == END_TITLE_STATE
    show_title.assert_awaited_once()
    queue.assert_not_called()
    asyncio.run(media.handle_day_story_end_title_state(update, session, 'Ниже'))
    asyncio.run(media.handle_day_story_end_title_state(update, session, 'С музыкой'))
    assert 'end_title_by_lang' not in shots[-1]
    queue.assert_not_called()

    asyncio.run(media.handle_day_story_end_title_state(update, session, 'Утвердить титр'))
    queue.assert_called_once()
    assert session['day_story_music'] is True
    assert session['day_story_end_title_approved'] is True
    assert shots[0] == {'scene': 1}
    assert shots[-1]['end_title_by_lang'] == {'ru': 'Уже не сегодня'}
    assert shots[-1]['end_title_style']['vertical_anchor_ratio'] > 0.5


def test_silent_day_story_disables_kling_audio_and_preserves_planned_duration():
    from app.handlers import handlers_state_media as media
    from app.story_generation import _fallback_video_prompt

    shot = {'day_story_silent': True, 'generation_mode': 'story', 'discipline_narrative_mode': 'day_story',
            'model': 'kling_3_0', 'duration_sec': 7, 'action': 'He closes the laptop.'}
    assert media._scene_video_runtime_policy(shot, {'generation_mode': 'story'})[2] is False
    prompt = media._compose_speechless_video_prompt(shot, 'ru', _fallback_video_prompt(shot))
    assert '7-second Kling' in prompt
    assert prompt.count('No audio.') == 1
    assert 'Audio enabled' not in prompt
    assert 'No dialogue, speech' in prompt
    assert 'He closes the laptop.' in prompt
    assert shot['duration_sec'] == 7


def test_kling_is_muted_for_other_project_modes_too():
    from app.handlers.handlers_state_media import _scene_video_runtime_policy

    assert _scene_video_runtime_policy({"model": "kling_3_0"}, {"generation_mode": "long"}) == (
        "kling_3_0", "kling", False,
    )
    assert _scene_video_runtime_policy({"model": "veo3_fast"}, {"generation_mode": "long"}) == (
        "veo3_fast", "veo", True,
    )


def test_render_foley_from_final_scene_lengths_without_music(tmp_path):
    import wave
    from app.day_story_silent import write_foley_stem

    path = tmp_path / "foley.wav"
    timeline = [
        ({"day_story_silent": True, "day_story_foley": [["buzz", 0.5, 0.2]]}, 2.0),
        ({"day_story_silent": True, "day_story_foley": [["close", 0.75, 0.15]]}, 4.0),
    ]
    assert write_foley_stem(path, timeline, 0.25)
    with wave.open(str(path), "rb") as reader:
        rate = reader.getframerate()
        assert reader.getnframes() == int(6.25 * rate)
        assert not any(reader.readframes(int(1.2 * rate)))
        assert any(reader.readframes(int(0.25 * rate)))
        reader.setpos(int(5.1 * rate))
        assert not any(reader.readframes(int(0.1 * rate)))
        assert any(reader.readframes(int(0.25 * rate)))


def test_spoken_end_caption_uses_one_timed_cue_and_mixes_over_the_scene(tmp_path):
    import wave
    from app.day_story_silent import END_TITLE, end_title_scene, write_foley_stem
    from app.inner_boss_mix import SAMPLE_RATE
    from app.post_production import _build_end_title_cue

    voice = tmp_path / 'line.wav'
    with wave.open(str(voice), 'wb') as audio:
        audio.setparams((1, 2, SAMPLE_RATE, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\x00\x20' * SAMPLE_RATE)
    scene = {'day_story_silent': True, **end_title_scene('lower', spoken=True), 'end_title_audio_path': str(voice)}
    cue, _ = _build_end_title_cue(scene, language='ru', start_sec=30, end_sec=37)
    assert cue['text'] == END_TITLE
    assert (cue['start_sec'], cue['end_sec']) == (35.0, 36.0)
    assert cue['vertical_anchor_ratio'] >= 0.8

    path = tmp_path / 'mix.wav'
    assert write_foley_stem(path, [({'day_story_silent': True}, 30), (scene, 7)], 0, closing_cue=cue,
                           closing_audio_path=voice)
    with wave.open(str(path), 'rb') as audio:
        assert audio.getnframes() == 37 * SAMPLE_RATE
        audio.setpos(34 * SAMPLE_RATE)
        assert not any(audio.readframes(SAMPLE_RATE))
        assert any(audio.readframes(SAMPLE_RATE))
        assert not any(audio.readframes(SAMPLE_RATE))


def test_kling_english_camera_command_leads_and_survives_retry_formatting(monkeypatch):
    from app.camera_direction import kling_scene_motion_prompt
    from app.handlers import handlers_state_media as media
    from app.syntax_telethon_fallback import _prepare_prompt_for_syntax

    move = 'Dolly in toward the desk until the laptop fills more of the frame.'
    scene = {'model': 'kling_3_0', 'generation_mode': 'story', 'duration_sec': 5, 'day_story_silent': True,
             'camera_design': {'camera_motion': 'Плавный наезд к столу.', 'camera_prompt_en': move}}
    rendered = kling_scene_motion_prompt(scene, 'ru', 'lang:ru Vasya gathers the cards.')
    assert rendered.splitlines()[1] == f'Approved camera movement: {move}'
    recomposed = media._force_video_prompt_aspect_ratio(media._compose_speechless_video_prompt(scene, 'ru', rendered), '9:16')
    retry = kling_scene_motion_prompt(scene, 'ru', recomposed)
    assert retry.splitlines()[1] == f'Approved camera movement: {move}'
    assert retry.count(move) == 1
    assert 'Плавный наезд' not in retry
    monkeypatch.setattr('app.syntax_telethon_fallback._shorten_prompt_for_syntax_with_gemini_sync',
                        lambda prompt, *, max_len: 'Vasya gathers the cards.')
    shortened, _ = _prepare_prompt_for_syntax(retry + ' Keep the opened laptop.' * 100, max_len=1000)
    assert shortened.startswith(f'lang:ru Approved camera movement: {move}')


def test_letter_title_approval_prepares_vasya_audio_only_on_approval(monkeypatch):
    from unittest.mock import Mock
    from app.handlers import handlers_state_media as media

    prepare_voice = Mock(return_value='/tmp/example-line.wav')
    finish = AsyncMock()
    monkeypatch.setattr(media, 'prepare_end_caption_audio', prepare_voice)
    monkeypatch.setattr(media, '_finish_scene_media_production', finish)
    monkeypatch.setattr(media, '_show_day_story_end_title', AsyncMock())
    shot = {'scene': 7}
    approved_style = {'editorial_style_id': '2', 'semantic_parts_by_lang': {'ru': ['Уже', 'не', 'сегодня']}}
    session = {'story_title': 'Уже не сегодня', 'generation_run_id': 'current',
               'overlay_title_style': approved_style, 'production': {'json_plan': [shot]}}
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    asyncio.run(media.handle_day_story_end_title_state(update, session, 'Ниже'))
    prepare_voice.assert_not_called()
    asyncio.run(media.handle_day_story_end_title_state(update, session, 'Утвердить титр'))
    prepare_voice.assert_called_once_with('current')
    finish.assert_awaited_once()
    assert shot['end_title_audio_path'] == '/tmp/example-line.wav'
    assert shot['end_title_by_lang'] == {'ru': 'Уже не сегодня'}
    assert shot['end_title_style']['editorial_style_id'] == '2'
    assert shot['end_title_style']['semantic_parts_by_lang'] == approved_style['semantic_parts_by_lang']


def test_closing_subtitle_uses_the_approved_title_renderer_and_final_timing():
    from app.day_story_silent import end_title_scene
    from app.post_production import _build_end_title_cue, _build_title_overlay_cue

    approved = {'editorial_style_id': '2', 'dim_opacity': 0.32}
    scene = end_title_scene('lower', spoken=True, approved_style=approved)
    cue, style = _build_end_title_cue(scene, language='ru', start_sec=30, end_sec=37)
    assert style['editorial_style_id'] == '2' and style['dim_opacity'] == 0.32
    assert cue['kind'] == 'title' and cue['word_timing'] == []
    assert (cue['start_sec'], cue['end_sec']) == (35, 37)
    assert _build_title_overlay_cue({'ru': 'Уже не сегодня'}, language='ru', duration_sec=2, closing_cue=cue) is None
    assert _build_title_overlay_cue({'ru': 'Другой титр'}, language='ru', duration_sec=2, closing_cue=cue)


def test_closing_audio_is_trimmed_and_reused(monkeypatch, tmp_path):
    import io
    import wave
    from unittest.mock import Mock
    from uuid import uuid4

    import pytest

    from app.ai_approval_service import _resolve_ffmpeg
    from app.day_story_silent import END_TITLE, prepare_end_caption_audio
    from app.discipline_modes import MALE_VOICE_ID
    from app.inner_boss_mix import SAMPLE_RATE

    if not _resolve_ffmpeg():
        pytest.skip('ffmpeg is unavailable')
    audio = io.BytesIO()
    with wave.open(audio, 'wb') as source:
        source.setparams((1, 2, SAMPLE_RATE, 0, 'NONE', 'not compressed'))
        silence = b'\x00\x00' * (SAMPLE_RATE // 3)
        tone = b'\x00\x30\x00\xd0' * (SAMPLE_RATE // 2)
        source.writeframes(silence + tone + silence)
    synthesize = Mock(return_value=SimpleNamespace(audio_bytes=audio.getvalue()))
    monkeypatch.setattr('app.elevenlabs_tts.generate_elevenlabs_speech', synthesize)
    monkeypatch.chdir(tmp_path)
    run_id = uuid4()
    path = prepare_end_caption_audio(run_id)
    assert prepare_end_caption_audio(run_id) == path
    synthesize.assert_called_once_with(END_TITLE, voice_id=MALE_VOICE_ID, language_code='ru')
    with wave.open(path) as closing_line:
        assert closing_line.getframerate() == SAMPLE_RATE
        assert 0.85 < closing_line.getnframes() / SAMPLE_RATE < 1.15
