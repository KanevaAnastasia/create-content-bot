import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.camera_direction import format_scene_review, stage_start_frame_prompt
from app.handlers import handlers_media_scene as media, handlers_state_scene as state
from app.handlers import handlers_state_media as runtime_media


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
    assert "Рука поднимает телефон к груди" not in format_scene_review(scenes, 1, stage="start")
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
    scene = {"start_frame_state": "Вася стоит над креслом. Между ним и сиденьем виден зазор.",
             "action": "Вася садится и кладёт руку на клавиатуру."}
    prompt = stage_start_frame_prompt(scene, "Камера видит стол через дверной проём.")
    assert scene["start_frame_state"] in prompt
    assert scene["action"] not in prompt
    assert "имеют приоритет" in prompt
    assert stage_start_frame_prompt(dict(scene, start_frame_prompt_raw_mode=True), "Ручной промпт") == "Ручной промпт"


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
