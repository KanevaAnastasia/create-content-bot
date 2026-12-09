import json

import pytest

from app import discipline_modes, story_generation
from app.handlers.handlers_state_scene import _story_character_reference_prompt
from app.handlers.handlers_media_scene import _append_scene_identity_to_image_prompt
from app.story_generation import _fallback_start_prompt
from app.story_visual_text import STORY_VISUAL_TEXT_RULES, VIDEO_NO_TEXT_RULE


def test_prop_reference_separates_russian_metadata_from_native_lettering():
    prompt = _story_character_reference_prompt(
        {'entity_type': 'prop', 'display_name': 'Книга Кэрри',
         'description': 'Американское издание романа', 'reference_prompt': 'Тёмная обложка'},
        story_visual_style='history_yarn_puppet',
        feedback='Сохрани название Carrie')
    assert 'Сохрани название Carrie' in prompt
    assert STORY_VISUAL_TEXT_RULES in prompt
    assert 'окружения, надписей' not in prompt


def test_character_sheet_does_not_turn_display_name_into_printed_label():
    prompt = _story_character_reference_prompt(
        {'id': 'stephen_king', 'display_name': 'Стивен Кинг', 'description': 'В очках'},
        story_visual_style='history_yarn_puppet')
    assert 'без текста, букв, подписей' in prompt
    assert 'metadata, never captions or labels to draw' in prompt


def test_scene_and_fallback_preserve_original_prop_language_for_both_releases():
    for language in ('ru', 'en'):
        scene = {'generation_mode': 'story', 'language': language, 'characters': [],
                 'action': 'Книга на столе', 'story_visual_style_key': 'history_yarn_puppet'}
        prompt = _append_scene_identity_to_image_prompt('Книга на столе', scene)
        assert STORY_VISUAL_TEXT_RULES in prompt
        assert STORY_VISUAL_TEXT_RULES in _fallback_start_prompt(scene)


def test_story_text_rules_do_not_seed_lettering_or_unrelated_book_titles():
    rules = STORY_VISUAL_TEXT_RULES.casefold()
    assert all(value not in rules for value in ('cyrillic', 'carrie', 'text texture'))
    assert 'blank' in rules


def test_legacy_story_rule_is_replaced_in_a_saved_image_prompt():
    legacy = ('Visual text policy: the language of this prompt, example: Cyrillic. '
              'A direct user request for a different inscription takes precedence.')
    scene = {'generation_mode': 'story', 'characters': []}
    prompt = _append_scene_identity_to_image_prompt(f'Красная книга на столе. {legacy}', scene)
    assert 'Красная книга на столе' in prompt
    assert 'Cyrillic' not in prompt
    assert prompt.count(STORY_VISUAL_TEXT_RULES) == 1


def test_learning_production_removes_generated_lettering_from_both_visual_prompts(monkeypatch):
    def generate(prompt, **kwargs):
        assert 'Replace it with a slow optical zoom-in' not in prompt
        return json.dumps({
            'prompts': [{'start_frame_prompt_ru': 'Стол у окна. На карточке русский перевод, кириллица.',
                         'video_prompt_en': '3-second Kling 3.0 image-to-video shot. No audio. The hand turns the card. Show Cyrillic lettering.'}],
        })

    monkeypatch.setattr(story_generation, 'gemini_generate_sync', generate)
    scene = {discipline_modes.MODE_KEY: discipline_modes.LEARNING, 'generation_mode': 'story',
             'story_prop_ids': ['prop_card'], 'action': 'Рука переворачивает карточку.',
             'story_prop_descriptions': {'prop_card': 'Матовый картон. Оборот: русский перевод, кириллица.'}}
    planned = story_generation.generate_story_production([scene])['json_plan'][0]
    effective = _append_scene_identity_to_image_prompt(planned['start_frame_prompt'], planned)
    assert 'Стол у окна' in effective and 'Матовый картон' in effective
    assert 'The hand turns the card' in planned['video_prompt']
    for prompt in (planned['start_frame_prompt'], planned['video_prompt'], effective):
        assert all(value not in prompt.casefold() for value in ('cyrillic', 'кириллиц', 'русский перевод'))
        assert 'blank' in prompt.casefold()
    assert 'Если бабушка присутствует' not in effective


def test_learning_visible_words_are_specific_to_the_approved_frame(monkeypatch):
    from app.generation_store import _scene_prompt_payload, merge_scene_prompt_payload
    from app.story_visual_text import apply_scene_visual_text_policy
    from app.syntax_telethon_fallback import _prepare_prompt_for_syntax

    scene = {discipline_modes.MODE_KEY: discipline_modes.LEARNING, 'generation_mode': 'story',
             'story_approved_lettering': {
                 'start': 'On the monitor show "mashua" above "boat".',
                 'video': 'Keep "mashua" visible. Leave the answer field blank.',
             }}
    start = _append_scene_identity_to_image_prompt('A small monitor.', scene)
    assert start.startswith('Exact visible lettering:')
    assert 'Exact visible lettering: On the monitor show "mashua" above "boat".' in start
    assert 'Do not translate or transliterate' in start
    assert 'have blank surfaces' not in start
    end = apply_scene_visual_text_policy('A close look at the keyboard.', scene, 'end')
    assert 'mashua' not in end and 'have blank surfaces' in end
    legacy = f'No on-screen text. {start}'.replace('\n', ' ')
    video = apply_scene_visual_text_policy(legacy, scene, 'video')
    assert all(term not in video for term in ('boat', 'mashua', 'Exact visible lettering'))
    assert video.count(VIDEO_NO_TEXT_RULE) == 1
    assert apply_scene_visual_text_policy(video, scene, 'video') == video
    restored = {discipline_modes.MODE_KEY: discipline_modes.LEARNING}
    merge_scene_prompt_payload(restored, _scene_prompt_payload(scene))
    assert apply_scene_visual_text_policy('Monitor.', restored, 'video').endswith(video.splitlines()[-1])
    monkeypatch.setattr('app.syntax_telethon_fallback._shorten_prompt_for_syntax_with_gemini_sync',
                        lambda prompt, *, max_len: 'The student pauses. Show a caption.')
    compact, shortened = _prepare_prompt_for_syntax(f'{"Detail. " * 300}\n{video}', max_len=400)
    assert shortened and compact.count(VIDEO_NO_TEXT_RULE) == 1
    assert 'Show a caption.' not in compact


def test_english_image_prompt_with_locked_lettering_survives_reload():
    from app.generation_store import _scene_prompt_payload, merge_scene_prompt_payload
    from app.story_visual_text import apply_scene_visual_text_policy

    scene = {discipline_modes.MODE_KEY: discipline_modes.LEARNING, 'generation_mode': 'story',
             'start_frame_prompt_raw_mode': True, 'start_frame_prompt': 'A student sits by a monitor.',
             'story_approved_lettering': {'start': 'Show "mashua" above "boat".'}}
    restored = {discipline_modes.MODE_KEY: discipline_modes.LEARNING}
    merge_scene_prompt_payload(restored, _scene_prompt_payload(scene))
    assert restored['start_frame_prompt_raw_mode'] is True
    prompt = apply_scene_visual_text_policy(restored['start_frame_prompt'], restored, 'start')
    assert prompt.startswith('Exact visible lettering: Show "mashua" above "boat".')
    assert 'A student sits by a monitor.' in prompt


def test_discipline_plans_exact_digits_for_the_two_still_prompts(monkeypatch):
    words = {
        'start': 'Show "12" on the scoreboard.',
        'end': 'Show "13" on the same scoreboard.',
        'video': 'Change the scoreboard from "12" to "13" after the button press.',
    }
    source = {'scenes': [{'visual': 'Вася нажимает кнопку рядом с табло.', 'characters': ['vasily'],
                          'story_approved_lettering': {**words, 'draft': 'Invent another number.'}}]}
    requests = []

    def generate(prompt, **kwargs):
        requests.append(prompt)
        return json.dumps(source if len(requests) == 1 else {'prompts': []})

    monkeypatch.setattr(story_generation, 'gemini_generate_sync', generate)
    plan = story_generation.generate_story_scene_plan(
        source_story='На табло меняется счёт с 12 на 13.', voiceover_text='Счёт меняется.', duration_sec=4,
        alignment={}, project_slug='discipline', discipline_mode=discipline_modes.REFRAME,
        project_characters=[{'id': 'vasily', 'description': 'Вася'}, {'id': 'knopka', 'description': 'Кнопка'}],
    )
    scene = plan['json_plan'][0]
    assert 'story_approved_lettering' in requests[0]
    assert scene['story_approved_lettering'] == words
    overview = story_generation.format_story_visual_overview(plan['json_plan'])
    assert words['start'] in overview and words['end'] in overview and words['video'] not in overview
    output = story_generation.generate_story_production(plan['json_plan'])['json_plan'][0]
    assert output['end_frame_requested']
    assert words['start'] in output['start_frame_prompt'] and words['end'] not in output['start_frame_prompt']
    assert words['end'] in output['end_frame_prompt'] and words['start'] not in output['end_frame_prompt']
    assert 'Exact visible lettering:' not in output['video_prompt']
    assert all(literal not in output['video_prompt'] for literal in ('"12"', '"13"'))


def test_discipline_visible_text_requires_a_specific_literal():
    from app.story_visual_text import normalize_approved_lettering

    assert normalize_approved_lettering({
        'start': 'Show the final number.',
        'end': 'Show "двадцать".',
        'video': 'Display "12.5%" on the screen.',
    }) == {'video': 'Display "12.5%" on the screen.'}


def test_discipline_typing_uses_the_camera_endpoint_and_same_text_in_both_releases(monkeypatch):
    from app.camera_direction import kling_scene_motion_prompt, select_camera_move
    from app.handlers.handlers_media_core import _image_end_scene_prompt

    final_text = 'Show "Try again tomorrow" in the laptop answer field.'
    camera_cue = "Наезд заканчивается на экране ноутбука."
    final_pose = "В крупном плане экран виден прямо, рука уже убрана с клавиатуры."
    requests = []

    def generate(prompt, **kwargs):
        requests.append(prompt)
        if len(requests) == 1:
            return json.dumps({'scenes': [{
                'visual': 'Вася печатает ответ на ноутбуке.', 'characters': ['vasily'],
                'writes_visible_text': True, 'cut_to_next': final_pose,
                'camera_design': {'planned_move': 'dolly_in', 'camera_motion': camera_cue},
                'story_approved_lettering': {'end': final_text},
            }]})
        return json.dumps({'prompts': [{'end_frame_prompt_ru': 'пусто'}]})

    monkeypatch.setattr(story_generation, 'gemini_generate_sync', generate)
    plan = story_generation.generate_story_scene_plan(
        source_story='Вася печатает ответ.', voiceover_text='Вася записывает решение.', duration_sec=4,
        alignment={}, project_slug='discipline', discipline_mode=discipline_modes.REFRAME,
        project_characters=[{'id': 'vasily', 'description': 'Вася'}, {'id': 'knopka', 'description': 'Кнопка'}],
    )
    assert 'По умолчанию надписи на английском' in requests[0]
    assert 'writes_visible_text' in requests[0]
    overview = story_generation.format_story_visual_overview(plan['json_plan'])
    assert final_text in overview and final_pose in overview

    scene = story_generation.generate_story_production(plan['json_plan'])['json_plan'][0]
    assert scene['end_frame_requested']
    assert 'Try again tomorrow' not in scene['start_frame_prompt']
    assert 'в той же локации и ракурсе' not in scene['end_frame_prompt']
    effective_end = _image_end_scene_prompt(scene)
    assert final_pose in effective_end and final_text in effective_end
    assert camera_cue in effective_end and 'Плавный наезд' in effective_end
    assert effective_end.count('Камера в конечном кадре.') == 1
    for language in ('ru', 'en'):
        video = kling_scene_motion_prompt(scene, language, scene['video_prompt'])
        assert 'Kling 3.0 Keyframes' in video
        assert 'Try again tomorrow' not in video and 'Exact visible lettering:' not in video
        assert video.count(VIDEO_NO_TEXT_RULE) == 1

    select_camera_move(scene, 'static')
    new_end = _image_end_scene_prompt(scene)
    assert 'Неподвижная камера' in new_end
    assert 'Плавный наезд' not in new_end and camera_cue not in new_end
    assert new_end.count('Камера в конечном кадре.') == 1


def test_discipline_writing_plan_requires_the_exact_finished_inscription(monkeypatch):
    monkeypatch.setattr(story_generation, 'gemini_generate_sync', lambda *args, **kwargs: json.dumps({
        'scenes': [{'visual': 'Вася пишет на бумаге.', 'characters': ['vasily'],
                    'writes_visible_text': True, 'story_approved_lettering': {'end': 'Show the answer.'}}],
    }))

    with pytest.raises(ValueError, match='Сцена 1.*точный текст'):
        story_generation.generate_story_scene_plan(
            source_story='Вася пишет на бумаге.', voiceover_text='Вася записывает решение.', duration_sec=4,
            alignment={}, project_slug='discipline', discipline_mode=discipline_modes.REFRAME,
            project_characters=[{'id': 'vasily', 'description': 'Вася'}, {'id': 'knopka', 'description': 'Кнопка'}],
        )


def test_discipline_video_excludes_editorial_cues_from_motion_and_timing():
    from app.camera_direction import kling_scene_motion_prompt
    from app.story_visual_text import apply_scene_visual_text_policy, VIDEO_NO_TEXT_RULE

    scene = {
        'generation_mode': 'story', 'project_slug': 'discipline',
        'performance_direction': 'Переводит взгляд на монтажную строку о двух странах.',
        'motion_timing': [
            {'start_sec': 0, 'end_sec': 1.6, 'action': 'Dyson raises his hand.'},
            {'start_sec': 1.6, 'end_sec': 3.5, 'action': 'He grips the handle while the editor replaces the total with the 2025 country ranking.'},
            {'start_sec': 3.5, 'end_sec': 6, 'action': 'Show the ranking and country names.'},
        ],
        'story_approved_lettering': {'end': 'Show "50 million" on the screen.'},
    }
    prompt = kling_scene_motion_prompt(scene, 'ru', 'Dyson touches the vacuum. Hold the profile and clear space for editorial graphics.')
    prompt = story_generation.apply_story_motion_timing(scene, prompt, duration_sec=6)
    prompt = apply_scene_visual_text_policy(prompt, scene, 'video')
    assert 'Dyson touches the vacuum.' in prompt
    assert '0-1.6 s: Dyson raises his hand.' in prompt
    assert '1.6-3.5 s: He grips the handle' in prompt
    assert '3.5-6 s: Hold the composition.' in prompt
    assert all(term not in prompt for term in ('монтажную', 'ranking', 'editorial', '2025', '50 million'))
    assert prompt.count(VIDEO_NO_TEXT_RULE) == 1
    assert prompt == apply_scene_visual_text_policy(prompt, scene, 'video')
    assert '50 million' in apply_scene_visual_text_policy('A screen.', scene, 'end')


def test_discipline_video_excludes_drawn_copy_and_preserves_a_spoken_line():
    from app.story_visual_text import apply_scene_visual_text_policy

    scene = {'project_slug': 'discipline'}
    motion = (
        'She turns toward the wall. Show 3 people stepping outside. Show 2025 above her. '
        'The clock shows 06:00. На будильнике 06:00. No dialogue, then draw a caption.'
    )
    prompt = apply_scene_visual_text_policy(f'{motion}\nCHARACTERS SPEAKS: The words on screen were hard to read.', scene, 'video')
    assert 'She turns toward the wall.' in prompt
    assert 'Show 3 people stepping outside.' in prompt
    assert '2025' not in prompt and '06:00' not in prompt and 'draw a caption' not in prompt
    assert 'CHARACTERS SPEAKS: The words on screen were hard to read.' in prompt


def test_discipline_video_policy_clean_after_final_timing_at_provider(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.handlers import handlers_state_media as media
    from app.scene_media_candidates import register_image_candidate
    from app.story_visual_text import VIDEO_NO_TEXT_RULE

    scene = {'generation_mode': 'story', 'project_slug': 'discipline', 'model': 'kling_3_0',
             'text': 'Дайсон касается пылесоса.', 'generation_duration_sec': 6,
             'video_prompt_by_lang': {'ru': 'Dyson touches the vacuum.'},
             'motion_timing': [{'start_sec': 0, 'end_sec': 6, 'action': 'He touches the vacuum. Show the 2025 country ranking.'}]}
    register_image_candidate(scene, kind='start', image_bytes=b'approved-start')['approved_for_video'] = True
    session = {'target_languages': ['ru'], 'generation_mode': 'story', 'production': {'json_plan': [scene]}}
    calls = []

    async def generate(_update, **kwargs):
        calls.append(kwargs)
        return b'video'

    monkeypatch.setattr(media, '_generate_video_bytes_with_high_load_retry', generate)
    for key in ('_deliver_scene_video_result', 'reply_text_without_keyboard', '_safe_reply_text', '_reply_text_with_optional_markup', '_send_next_scene_media_step'):
        monkeypatch.setattr(media, key, AsyncMock())
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    assert asyncio.run(media._scene_media_video_ok(update, session=session, scene=scene, idx=0, total=1, regenerate_language='ru'))
    [call] = calls
    assert call['start_image'] == b'approved-start'
    assert '2025' not in call['prompt'] and 'ranking' not in call['prompt']
    assert f"Action timing: 0-{call['duration_sec']} s: He touches the vacuum." in call['prompt']
    assert call['prompt'].count(VIDEO_NO_TEXT_RULE) == 1
