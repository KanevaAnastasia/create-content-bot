import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.camera_direction import format_scene_review, stage_start_frame_prompt
from app.handlers import handlers_media_scene as media, handlers_state_scene as state
from app.handlers import handlers_state_media as runtime_media


@pytest.mark.parametrize(("approved", "needs_end"), [(True, False), (True, True), (False, False)])
def test_planned_story_start_uses_only_the_approved_previous_clip(monkeypatch, approved, needs_end):
    from app.scene_media_candidates import register_video_candidate, selected_image_bytes_for_video

    previous = {
        "generation_mode": "story", "characters": ["vasily"], "location": "ванная",
        "cut_to_next": "Пальцы в двух сантиметрах от крышки.",
        "match_cut": "gesture", "next_start_pose": "Та же кисть у закрытой коробочки.",
    }
    scene = {
        "generation_mode": "story", "characters": ["vasily"], "location": "ванная",
        "model": "kling_3_0", "use_previous_video_last_frame": True,
        "action": "Вася открывает коробочку.",
    }
    if needs_end:
        scene.update(end_frame_requested=True, end_frame_prompt="Коробочка в конце открыта.")
    clip = register_video_candidate(previous, language="ru", video_bytes=b"previous video")
    clip["approved_for_production"] = approved
    register_video_candidate(previous, language="ru", video_bytes=b"unapproved replacement")
    session = {
        "production": {"json_plan": [previous, scene]}, "image_scene_index": 1,
        "scene_media_substep": "start_prompt",
    }
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock(), reply_photo=AsyncMock()))
    card = AsyncMock()
    extract = AsyncMock()
    monkeypatch.setattr(media, "_send_scene_generation_approval", card)
    monkeypatch.setattr(runtime_media, "_scene_media_start_ok", AsyncMock(side_effect=AssertionError("image generation")))
    monkeypatch.setattr(runtime_media, "_persist_image_state_best_effort", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runtime_media, "_persist_image_candidate_best_effort", lambda *_args, **_kwargs: None)

    async def thread_call(_fn, **kwargs):
        await extract(**kwargs)
        return b"actual last frame"

    monkeypatch.setattr(runtime_media, "asyncio", SimpleNamespace(to_thread=thread_call))
    asyncio.run(media._send_next_scene_media_step(update, session))
    assert "из последнего кадра видео сцены 1" in card.await_args.args[1]
    asyncio.run(runtime_media._approve_planned_scene_start(update, session=session, scene=scene, idx=1))
    if approved:
        extract.assert_awaited_once_with(video_bytes=b"previous video")
        assert selected_image_bytes_for_video(scene, kind="start") == b"actual last frame"
        assert scene["continuation_source_video_candidate_id"] == clip["candidate_id"]
        assert session["scene_media_substep"] == ("end_prompt" if needs_end else "video_prompt")
    else:
        extract.assert_not_awaited()
        assert session["scene_media_substep"] == "start_prompt"
        assert "нужен утверждённый клип" in card.await_args.args[1]


@pytest.mark.parametrize("changes", [
    {"location": "улица"}, {"lighting_transition_reason": "прошла ночь"},
    {"characters": ["vasily", "knopka"]}, {"start_frame_prompt_raw_mode": True},
])
def test_planned_previous_video_frame_needs_the_same_visible_setup(changes):
    from app.camera_direction import previous_video_frame_is_planned

    previous = {
        "location": "ванная", "characters": ["vasily"], "match_cut": "gesture",
        "cut_to_next": "Кисть у коробочки.", "next_start_pose": "Та же кисть.",
    }
    scene = {
        "generation_mode": "story", "location": "ванная", "characters": ["vasily"],
        "use_previous_video_last_frame": True,
    }
    assert previous_video_frame_is_planned(previous, scene)
    assert not previous_video_frame_is_planned(previous, {**scene, **changes})


def test_staging_start_prompt_is_idempotent():
    scene = {'generation_mode': 'story', 'start_frame_state': 'Книга уже раскрыта рядом с чашкой.'}
    staged = stage_start_frame_prompt(scene, 'Средний план сбоку.')
    assert stage_start_frame_prompt(scene, staged) == staged


def test_generated_frame_compression_keeps_literal_copy():
    from app.handlers.handlers_media_scene import compact_generated_frame_prompt

    stove = 'Плита стоит на полу у стены и видна только у края кадра.'
    lettering = 'На карточке дословно «Very good. Very good.»'
    prompt = f'Стартовый кадр. {stove}\n\nРеквизит. {stove}\n\n{lettering}'
    compact = compact_generated_frame_prompt(prompt)
    assert compact.count(stove) == 1
    assert lettering in compact


def test_overlay_review_does_not_describe_generic_static_end_frame_when_camera_moves():
    scene = {'generation_mode': 'story', 'project_slug': 'grandma_kitchen',
             'camera_design': {'planned_move': 'slider_right', 'requires_end_frame': True,
                               'end_framing': 'Чайник справа от стойки, косяк вне кадра.'}}
    review = format_scene_review([scene], 0, stage='end')
    assert 'Чайник справа от стойки' in review
    assert 'тот же ракурс' not in review


def test_fallback_still_uses_approved_framing_and_opening_state():
    from app.handlers.handlers_media_core import _image_scene_prompt

    scene = {
        'project_slug': 'discipline', 'generation_mode': 'story', 'characters': ['vasily'],
        'shot_type': 'medium shot', 'action': 'Вася читает выбранную страницу.',
        'start_frame_state': 'Книга лежит открытой у чашки, Вася смотрит на чашку.',
        'narration_excerpt': 'Сделайте привычку заметной.',
    }
    prompt = _image_scene_prompt(scene)
    assert 'medium shot' in prompt
    assert 'не medium shot' not in prompt
    assert scene['start_frame_state'] in prompt
    assert scene['action'] not in prompt
    assert scene['narration_excerpt'] not in prompt


def test_non_culinary_fallback_does_not_invent_cooking_cast():
    from app.handlers.handlers_media_core import _image_scene_prompt

    scene = {'project_slug': 'discipline', 'generation_mode': 'advertising', 'characters': ['vasily'],
             'shot_type': 'wide', 'aspect_ratio': '16:9', 'action': 'Вася несёт коробку.'}
    prompt = _image_scene_prompt(scene)
    assert '16:9' in prompt and 'wide' in prompt and 'vasily' in prompt
    assert 'бабушк' not in prompt.casefold() and 'рыжий кот' not in prompt.casefold()


@pytest.mark.parametrize(('project', 'mode', 'stage'), [
    ('grandma_kitchen', 'normal', 'start'),
    ('grandma_kitchen', 'advertising', 'start'),
    ('discipline', 'story', 'start'),
    ('grandma_kitchen', 'normal', 'end'),
    ('discipline', 'story', 'end'),
])
def test_still_approval_shows_the_prompt_that_reaches_provider(monkeypatch, project, mode, stage):
    from app.handlers.handlers_media_core import _encode_b64

    scene = {
        'start_frame_prompt': 'Одна чашка и рука у края стола.',
        'end_frame_prompt': 'Рука отведена. Чашка стоит справа.',
        'end_frame_requested': True,
        'start_frame_image_b64': _encode_b64(b'approved-start'),
        'characters': ['grandma' if project == 'grandma_kitchen' else 'vasily'],
    }
    unrelated = {'characters': ['prior-scene-character']}
    session = {
        'selected_project_key': project, 'generation_mode': mode,
        'production': {'json_plan': [unrelated, scene]}, 'image_scene_index': 1,
        'scene_media_substep': f'{stage}_prompt', 'target_languages': ['ru'],
        'recipe_full_text': 'Сейчас я покажу, как сделать чак-чак.',
    }
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    generate = AsyncMock(return_value=SimpleNamespace(data=b'new-image', model='mock'))
    monkeypatch.setattr(runtime_media, '_load_scene_reference_images',
                        lambda target, **kw: [b'unrelated'] if target is unrelated else [b'current-character'])
    monkeypatch.setattr(runtime_media, '_generate_scene_image_result', generate)
    monkeypatch.setattr(runtime_media, '_safe_reply_photo', AsyncMock(return_value=SimpleNamespace(message_id=5)))
    monkeypatch.setattr(runtime_media, '_send_image_reference_debug', AsyncMock())
    monkeypatch.setattr(runtime_media, '_persist_image_candidate_best_effort', lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime_media, '_persist_message_link_best_effort', lambda *args, **kwargs: None)
    monkeypatch.setattr(state, '_maybe_ask_title_on_first_frame', AsyncMock(return_value=False))
    approval = AsyncMock()
    monkeypatch.setattr(media, '_send_scene_generation_approval', approval)

    asyncio.run(media._send_next_scene_media_step(update, session))
    approval_text = approval.await_args.args[1]
    if stage == 'end':
        asyncio.run(runtime_media._scene_media_end_ok(update, session=session, scene=scene, idx=1))
    else:
        asyncio.run(runtime_media._scene_media_start_ok(update, session=session, scene=scene, idx=1))
    prompt = generate.await_args.args[0]
    assert prompt in approval_text
    expected_references = [b'approved-start', b'current-character'] if stage == 'end' else [b'current-character']
    assert generate.await_args.kwargs['reference_images'] == expected_references
    assert 'Сейчас я покажу' not in prompt
    if project == 'discipline':
        assert 'ПОСТОЯННАЯ ГЕОМЕТРИЯ КУХНИ' not in prompt
    if mode == 'advertising':
        assert 'REAL DISH VISUAL REQUIREMENTS' not in prompt


@pytest.mark.parametrize('mode,model', [
    ('silence', ''), ('story', ''), ('story', 'veo3_fast'), ('visualization', ''),
    ('long', 'kling_3_0'), ('normal', 'kling_3_0'),
])
def test_saved_kling_motion_is_in_approval_and_retry(mode, model):
    move = 'Камера едет вправо за ложкой и замирает над чашкой.'
    foreground = 'Край занавески колышется от сквозняка.'
    scene = {
        'generation_mode': mode, 'model': model, 'video_prompt': 'Grandma stirs the soup.',
        'prompt_meta_json': {'camera_design': {'camera_motion': move, 'foreground_motion': foreground}},
    }
    assert move in media._video_approval_text(scene, 0, 1)
    pending = {'source': 'scene_batch', 'entries_by_lang': {'ru': {'prompt': 'Old prompt.'}}}
    runtime_media._refresh_video_provider_choice_payloads(scene, pending, ['ru'])
    prompt = runtime_media._scene_syntax_prompt_for_language(scene, 'ru', pending['entries_by_lang']['ru']['prompt'])
    assert prompt.count(move) == prompt.count(foreground) == 1


def test_runtime_keeps_veo_raw_overrides_and_static_kling_unchanged():
    design = {'camera_motion': 'Короткий наезд.'}
    for extra in ({'model': 'veo3_fast', 'camera_design': design},
                  {'camera_design': design, 'video_prompt_raw_by_lang': {'ru': True}},
                  {'camera_design': {'framing': 'Из-за косяка.'}}):
        scene = {'generation_mode': 'silence', 'video_prompt': 'Same framing.', **extra}
        assert runtime_media._scene_video_prompt_for_language(scene, 'ru') == 'Same framing.'
        assert 'Короткий наезд' not in media._video_approval_text(scene, 0, 1)


def test_story_retry_respects_approved_source_boundaries():
    scene = {'generation_mode': 'story', 'video_prompt': 'He sits.',
             'camera_design': {'camera_motion': 'Tilt up to the ceiling.'}}
    for prompt in (media._video_approval_text(scene, 1, 1),
                   runtime_media._scene_syntax_prompt_for_language(scene, 'ru', scene['video_prompt'])):
        assert 'Tilt up' not in prompt
        assert 'Approved camera movement:' in prompt

    scene['camera_design']['camera_motion'] = 'Slide to the right.'
    scene['video_prompt'] += '\nApproved camera movement: Slide to the right.'
    prompt = runtime_media._scene_video_prompt_for_language(scene, 'ru')
    assert 'Keep the camera strictly inside the existing source-image boundaries' in prompt
    assert prompt.endswith('Approved camera movement: Slide to the right.')


def test_explicit_camera_feedback_replaces_previous_kling_move():
    from app.camera_direction import update_kling_camera_design_from_feedback

    scene = {'model': 'kling_3_0', 'video_prompt': 'Hero turns.\nApproved camera movement: Slide left.',
             'camera_design': {'framing': 'Через плечо.', 'camera_motion': 'Slide left.'}}
    update_kling_camera_design_from_feedback(scene, 'Hero turns.\nApproved camera movement: Hold the camera fixed.')
    assert scene['camera_design']['framing'] == 'Через плечо.'
    prompt = runtime_media._scene_video_prompt_for_language(scene, 'ru')
    assert 'Slide left.' not in prompt
    assert prompt.endswith('Approved camera movement: Hold the camera fixed.')


def test_syntax_compaction_keeps_exact_approved_camera_and_foreground(monkeypatch):
    from app.syntax_telethon_fallback import _prepare_prompt_for_syntax

    monkeypatch.setattr('app.syntax_telethon_fallback._shorten_prompt_for_syntax_with_gemini_sync',
                        lambda prompt, *, max_len: 'Hands stir the sauce.')
    move = 'Approved camera movement: Slide to the right until the spoon is in focus.'
    foreground = 'Foreground motion: A falling leaf crosses the frame just before the slide stops.'
    prompt = f"lang:ru {'Detail. ' * 300}\n{move}\n{foreground}\n{'More action. ' * 200}"
    compact, shortened = _prepare_prompt_for_syntax(prompt, max_len=1000)
    assert shortened and len(compact) <= 1000
    assert compact.startswith('lang:ru ')
    assert compact.count(move) == compact.count(foreground) == 1


def test_review_shows_actual_handoff_on_both_sides_of_a_shot():
    scenes = [
        {"action": "Вася открывает пустой черновик.", "cut_to_next": "Он задерживает руку над клавиатурой."},
        {"action": "Телефон вибрирует, Вася оборачивается.",
         "camera_design": {"framing": "Через плечо видны экран и телефон.",
                           "foreground_motion": "Рука поднимает телефон к груди."},
         "performance_direction": "Сначала на звук реагируют уши Кнопки, потом взгляд Васи.",
         "cut_to_next": "Вася оставляет телефон на столе.",
         "match_cut": "gesture", "next_start_pose": "Рука Васи там же, теперь над колодой."},
        {"action": "Вася ставит первую карту.", "camera_design": {"framing": "Уровень столешницы."}},
    ]
    video = format_scene_review(scenes, 1, stage="video")
    assert "Он задерживает руку над клавиатурой" in video
    assert "Через плечо видны экран и телефон" in video
    assert "Рука поднимает телефон к груди" in video
    assert "Сначала на звук реагируют уши Кнопки" in video
    assert "Склейка по жесту" in video
    assert "Рука Васи там же, теперь над колодой" in video
    assert "Проверить в клипе" in video
    assert "Рука поднимает телефон к груди" in format_scene_review(scenes, 1, stage="start")
    assert "Финал ролика" in format_scene_review(scenes, 2, stage="video")


def test_ordinary_project_media_sends_review_before_the_generation_controls(monkeypatch):
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    session = {"selected_project_key": "grandma_kitchen", "image_scene_index": 0,
               "production": {"json_plan": [
                   {"action": "Бабушка ставит форму на стол.", "shot_type": "close-up"},
                   {"action": "Тимоша нюхает яблоко."},
               ]}}
    monkeypatch.setattr(state, "_maybe_ask_title_on_first_frame", AsyncMock(return_value=False))
    monkeypatch.setattr(media, "_image_approval_text", lambda *_args, **_kwargs: "Технический промпт")
    asyncio.run(media._send_next_scene_media_step(update, session))
    calls = update.message.reply_text.await_args_list
    assert "Бабушка ставит форму на стол" in calls[0].args[0]
    assert "Тимоша нюхает яблоко" in calls[0].args[0]
    assert len(calls) == 1
    assert calls[0].args[0].endswith("Технический промпт")
    assert calls[0].kwargs.get("reply_markup") is not None


def test_long_video_prompt_keeps_short_shot_plan_next_to_approval(monkeypatch):
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    session = {
        "selected_project_key": "discipline", "image_scene_index": 0, "scene_media_substep": "video_prompt",
        "production": {"json_plan": [
            {"action": "Вася поднимает телефон.", "camera_direction": "Через плечо."},
            {"action": "Вася ставит карту на стол."},
        ]},
    }
    monkeypatch.setattr(state, "_maybe_ask_title_on_first_frame", AsyncMock(return_value=False))
    monkeypatch.setattr(media, "_video_approval_text", lambda *_args, **_kwargs: "technical " * 720)
    monkeypatch.setattr(media, "selected_image_bytes_for_video", lambda *_args, **kw: b"start" if kw["kind"] == "start" else None)
    monkeypatch.setattr(media, "safe_reply_photo", AsyncMock())

    asyncio.run(media._send_next_scene_media_step(update, session))

    calls = update.message.reply_text.await_args_list
    assert len(calls) > 2
    assert all(call.kwargs.get("reply_markup") is None for call in calls[:-1])
    assert "Вася поднимает телефон." in calls[-1].args[0]
    assert "Вася ставит карту на стол." in calls[-1].args[0]
    assert calls[-1].kwargs.get("reply_markup") is not None


def test_start_frame_precondition_is_distinct_from_the_video_action():
    scene = {"generation_mode": "story", "lighting": "Лампа освещает пустое сиденье.",
             "start_frame_state": "Вася стоит над креслом. Между ним и сиденьем виден зазор.",
             "action": "Вася садится и кладёт руку на клавиатуру."}
    prompt = stage_start_frame_prompt(scene, "Камера видит стол через дверной проём.")
    assert scene["start_frame_state"] in prompt
    assert scene["lighting"] in prompt
    assert scene["action"] not in prompt
    assert "имеют приоритет" in prompt
    assert stage_start_frame_prompt(dict(scene, start_frame_prompt_raw_mode=True), "Ручной промпт") == "Ручной промпт"


def test_story_end_image_keeps_only_the_outgoing_pose():
    from app.handlers.handlers_media_core import _image_end_scene_prompt

    scene = {"generation_mode": "story", "end_frame_requested": True,
             "end_frame_prompt": "Крупный план у окна.",
             "cut_to_next": "Ладонь замирает над меткой.",
             "next_start_pose": "Следующее утро, лампа погашена.",
             "performance_direction": "Рука опускается к карточке."}
    prompt = _image_end_scene_prompt(scene)
    assert prompt.count(scene["cut_to_next"]) == 1
    assert scene["next_start_pose"] not in prompt and scene["performance_direction"] not in prompt


def test_story_video_priority_survives_compaction_and_respects_raw_prompt(monkeypatch):
    from app.camera_direction import kling_scene_motion_prompt
    from app.syntax_telethon_fallback import _prepare_prompt_for_syntax

    monkeypatch.setattr('app.syntax_telethon_fallback._shorten_prompt_for_syntax_with_gemini_sync',
                        lambda prompt, *, max_len: 'The hand pauses.')
    scene = {"generation_mode": "story", "performance_direction": "Ладонь замирает в сантиметре над меткой."}
    priority = f"Acting and attention: {scene['performance_direction']}"
    legacy = f"lang:ru {'Detail. ' * 300} {priority} Finish on the end frame."
    staged = kling_scene_motion_prompt(scene, "ru", legacy)
    assert staged.splitlines()[-1] == priority and staged.count(priority) == 1
    compact, shortened = _prepare_prompt_for_syntax(staged, max_len=200)
    assert shortened and compact.count(priority) == 1
    raw = "Use the supplied start and end frames."
    assert kling_scene_motion_prompt(dict(scene, video_prompt_raw_by_lang={"ru": True}), "ru", raw) == raw


def test_provider_retry_never_resends_a_skipped_end_frame():
    scene = {"end_frame_requested": False}
    pending = {"entries_by_lang": {"ru": {"start_image_b64": "saved-start", "end_image_b64": "old-end"}}}
    payload = runtime_media._scene_video_provider_payload_for_language(scene, pending, "ru")
    assert payload["start_image_b64"] == "saved-start"
    assert "end_image_b64" not in payload


def test_planned_camera_motion_is_visible_in_review_and_applies_only_to_video():
    from app.camera_direction import apply_camera_design, normalize_camera_design

    move = "Камера плавно едет влево вслед за рукой и останавливается у карты."
    foreground = "Край шторы колышется при сквозняке."
    design = {"framing": "Край косяка, рука и окно.", "camera_motion": move, "foreground_motion": foreground}
    scene = {"action": "Вася ставит карту.", "camera_design": normalize_camera_design(design)}
    assert scene["camera_design"]["camera_motion"] == move
    still, video = apply_camera_design(scene, "Рука держит карту над столом.", "Animate the hand.")
    assert move not in still and "Край косяка" in still
    assert move in video and foreground in video
    review = format_scene_review([scene], 0, stage="video")
    assert "Движение камеры. " + move in review
    assert "Движение перед камерой. " + foreground in review


def test_story_end_frame_review_shows_purpose_and_compact_camera():
    scene = {
        "generation_mode": "story", "shot_type": "close-up", "action": "Вася тянется к карточке.",
        "performance_direction": "Зазор между пальцами и меткой виден на фоне тёплого света лампы.",
        "camera_design": {"planned_move": "stationary_handheld", "framing": "Низко у столешницы.",
                          "camera_motion": "Едва заметное покачивание по ходу движения ладони."},
        "end_frame_requested": True, "end_frame_prompt": "Ладонь зависла над карточкой.",
        "match_cut": "composition", "cut_to_next": "Рука в сантиметре над карточкой.",
        "next_start_pose": "На следующее утро ладонь в том же месте.",
    }
    scenes = [scene, {"action": "Вася отводит руку."}]
    review = format_scene_review(scenes, 0, stage="end")
    assert "Камера. Крупный план." in review
    assert f"Что важно. {scene['performance_direction']}" in review
    assert "Едва заметное покачивание по ходу движения" not in review
    assert "Зачем нужен конечный кадр. Склейка по композиции. На следующее утро ладонь в том же месте." in review
    assert review.count(scene["next_start_pose"]) == 1
    assert "Зачем нужен конечный кадр" not in format_scene_review(
        [dict(scene, end_frame_requested=False), scenes[1]], 0, stage="end",
    )


@pytest.mark.parametrize("substep", ["start_image_approval", "end_image_approval"])
def test_image_approval_explains_planned_end_frame(monkeypatch, substep):
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    scene = {
        "generation_mode": "story", "end_frame_requested": True, "end_frame_prompt": "Ладонь над столом.",
        "match_cut": "gesture", "cut_to_next": "Ладонь замирает.", "next_start_pose": "Та же поза у окна.",
    }
    session = {"scene_media_substep": substep, "production": {"json_plan": [scene, {}]}}
    monkeypatch.setattr(state, "_maybe_ask_title_on_first_frame", AsyncMock(return_value=False))
    asyncio.run(media._send_next_scene_media_step(update, session))
    message = update.message.reply_text.await_args.args[0]
    assert "Зачем нужен конечный кадр. Склейка по жесту. Та же поза у окна." in message
def test_kitchen_frame_adds_stove_geometry_only_to_relevant_shots():
    from app.grandma_kitchen import KITCHEN_LAYOUT_RULES

    scene = {"project_slug": "grandma_kitchen"}
    table = media._scene_frame_style_prompt(
        "Крупный план рук: бабушка выкладывает ягоды в миску.", scene, False,
    )
    stove = media._scene_frame_style_prompt(
        "Боковой план: бабушка ставит сотейник на плиту.", scene, False,
    )
    assert "Image interior direction:" in table
    assert KITCHEN_LAYOUT_RULES not in table
    assert "Frame grandma waist-up" not in table
    assert KITCHEN_LAYOUT_RULES in stove
    assert "Камера сбоку от бабушки" not in stove
