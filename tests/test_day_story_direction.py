import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app import discipline_modes as modes, story_generation as story, story_style_previews as previews
from app.discipline_queue import build_story_session
from app.handlers import handlers_state_start as start


def test_queue_day_story_offers_styles_before_exact_script(monkeypatch):
    row = SimpleNamespace(id='idea', mode='day_story', title='Уже не сегодня', script='Уже не сегодня.',
                          direction='Вася закрывает ноутбук.', review_plan='')
    session = build_story_session(row)
    assert session['state'] == start.STATE_WAITING_STORY_STYLE_CHOICE
    labels = [style['label'] for _, _, style in previews.page_items(session)]
    assert labels[:2] == ['Сухая акварель', 'Ретро-мультфильм']
    assert labels[-3:] == ['Живописная сказка', 'Кукольная миниатюра', 'Тёплая сказочная 3D']
    render = AsyncMock()
    monkeypatch.setattr(start, '_start_initial_story_voiceover', render)
    monkeypatch.setattr(start, 'SESSIONS', {})
    message = SimpleNamespace(reply_text=AsyncMock())
    asyncio.run(start._handle_waiting_story_style_choice_state(SimpleNamespace(message=message), None,
        chat_id=1, session=session, text=labels[-1]))
    assert session['state'] == start.STATE_WAITING_STORY_SCRIPT_APPROVAL
    assert session['story_voiceover_text'] == row.script
    render.assert_not_awaited()


def test_reopening_style_menu_sends_previews_to_the_queue_chat():
    from app.discipline_queue import _show_story_start_menu

    bot = SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock())
    session = {'state': start.STATE_WAITING_STORY_STYLE_CHOICE, modes.MODE_KEY: modes.DAY_STORY}
    assert asyncio.run(_show_story_start_menu(bot, 123, session))
    assert bot.send_photo.await_count == 17
    assert all(call.args == (123,) for call in bot.send_photo.await_args_list)
    assert bot.send_message.await_args.kwargs['reply_markup']


def test_selected_storybook_sample_sets_proportions_and_identity_supplies_recognizable_traits(monkeypatch, tmp_path):
    from app.handlers import handlers_state_scene as scene

    asset = tmp_path / 'knopka.jpg'
    asset.write_bytes(b'original-knopka')
    character = {'id': 'discipline_knopka', 'display_name': 'Кнопка', 'asset_uri': asset.as_uri(),
                 'requires_reference': True, 'description': 'Лилово-серая белочка-мышка с большими ушами.'}
    session = {'story_character_bible': [character], 'story_visual_style': 'painted_fairytale'}
    request = {}

    def generate(prompt, **kwargs):
        request.update(prompt=prompt, **kwargs)
        return b'new-knopka'

    monkeypatch.setattr(scene, 'generate_image_vertex', generate)
    monkeypatch.setattr(scene, 'safe_reply_photo', AsyncMock())
    monkeypatch.setattr(scene, '_store_story_character_image', lambda *args: str(tmp_path / 'saved.png'))
    monkeypatch.setattr(scene, 'SESSIONS', {})
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    asyncio.run(scene._generate_story_character_reference(update, chat_id=1, session=session, index=0))
    style_example, identity = request['reference_images']
    assert identity == b'original-knopka'
    assert style_example.startswith(b'\xff\xd8')
    assert 'Изображаемый персонаж: Кнопка' in request['prompt']
    assert 'Первое изображение задаёт стилистику, пропорции, фактуру и свет' in request['prompt']
    assert 'Второе изображение подсказывает узнаваемые черты' in request['prompt']
    assert 'никаких других персонажей' in request['prompt'].lower()


def test_day_story_persists_framing_motion_and_style_reference_requirements(monkeypatch):
    camera = {'framing': 'Door jamb near lens, Vasily and laptop midground, window behind.',
              'foreground_motion': 'The curtain edge stirs once beside the lens.'}
    scenes = [{'characters': ['vasily'], 'visual': 'Вася смотрит на письмо.', 'props': ['prop_clock'],
               'camera_direction': 'locked-off camera', 'camera_design': camera}] * 2
    requests = []

    def generate(prompt, **kwargs):
        requests.append(prompt)
        if len(requests) == 1:
            return json.dumps({'scenes': scenes, 'props': [{'id': 'prop_clock', 'display_name': 'Часы',
                'description': 'Настольные часы', 'is_key_story_prop': True}]})
        return json.dumps({'prompts': [{}] * 2})

    monkeypatch.setattr(story, 'gemini_generate_sync', generate)
    monkeypatch.setattr(story, 'build_semantic_narration_beats', lambda *a: [
        {'beat': i + 1, 'start_sec': i * 5, 'end_sec': (i + 1) * 5, 'narration_excerpt': 'Смотрит.'}
        for i in range(2)])
    result = story.generate_story_scene_plan(source_story='Вася откладывает письмо.', voiceover_text='Уже не сегодня.',
        duration_sec=10, alignment={}, project_slug='discipline', discipline_mode=modes.DAY_STORY,
        story_visual_style='warm_storybook_3d', project_characters=[
            {'id': 'vasily', 'description': 'Вася', 'asset_uri': 'file:///identity.png'},
            {'id': 'knopka', 'description': 'Кнопка', 'asset_uri': 'file:///cat.png'},
            {'id': 'anastasia', 'description': 'Анастасия'}])
    assert {a['id'] for a in result['character_bible'] if a['requires_reference']} == {'vasily', 'knopka', 'prop_clock'}
    assert result['json_plan'][0]['story_visual_style_key'] == 'warm_storybook_3d'
    assert result['json_plan'][0]['characters'] == ['vasily', 'knopka']
    from app.generation_store import _scene_prompt_payload, merge_scene_prompt_payload
    restored = {}
    merge_scene_prompt_payload(restored, _scene_prompt_payload(result['json_plan'][0]))
    assert restored['camera_design'] == camera
    shot = story.generate_story_production(result['json_plan'])['json_plan'][0]
    assert camera['framing'] in shot['start_frame_prompt']
    assert camera['foreground_motion'] not in shot['start_frame_prompt']
    assert camera['foreground_motion'] in shot['video_prompt']
    assert shot['camera_direction'] == 'locked-off camera'
    assert 'передний план' in requests[0]
