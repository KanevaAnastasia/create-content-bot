import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.handlers import handlers_state_media as media
from app.handlers.handlers_media_scene import _image_approval_text
from app.scene_media_candidates import register_image_candidate, selected_image_bytes_for_video


@pytest.mark.parametrize("substep", ["start_prompt", "start_image_approval"])
def test_choose_project_character_then_generate_with_outfit(monkeypatch, tmp_path, substep):
    reference = tmp_path / "daughter portrait.png"
    reference.write_bytes(b"daughter-reference")
    project_characters = [{"id": "daughter", "display_name": "Дочка", "asset_uri": reference.as_uri()}]
    project_catalog = Mock(return_value=(project_characters if substep == "start_prompt" else [], None))
    monkeypatch.setattr("app.project_profiles.project_story_characters", project_catalog)
    monkeypatch.setattr("app.assets.ASSETS", {"characters": {"daughter": {"base": str(reference)}}})
    monkeypatch.setattr(media, "_send_image_reference_debug", AsyncMock())
    generate = AsyncMock(return_value=SimpleNamespace(data=b"generated", model="test-model"))
    monkeypatch.setattr(media, "_generate_scene_image_result", generate)
    monkeypatch.setattr(media, "_persist_image_state_best_effort", Mock())
    scene = {"start_frame_prompt": "Солнечная кухня", "characters": ["grandma"]}
    next_scene = {"start_frame_prompt": "Сад", "characters": []}
    if substep == "start_image_approval":
        old_image = register_image_candidate(scene, kind="start", image_bytes=b"previous-image")
        old_image.update(liked=True, approved_for_video=True)
    session = {
        "selected_project_key": "grandma_kitchen",
        "scene_media_substep": substep,
        "production": {"json_plan": [scene, next_scene]},
        "scenes_plan": [dict(scene), dict(next_scene)],
    }
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock(), reply_photo=AsyncMock()))

    def handle(text):
        return asyncio.run(media._handle_waiting_scene_media_state(
            update, SimpleNamespace(), chat_id=1, session=session, text=text,
        ))

    assert ("Добавить персонажа",) in media.scene_media_keyboard_snapshot(session).rows
    assert handle("ПРОМПТ:")
    assert ("Добавить персонажа",) in media.scene_media_keyboard_snapshot(session).rows
    assert handle("Добавить персонажа")
    project_catalog.assert_called_once_with("grandma_kitchen")
    assert media.scene_media_keyboard_snapshot(session).rows.count(("Дочка",)) == 1
    assert handle("Дочка")
    generate.assert_not_called()
    assert scene["start_frame_prompt"] == "Солнечная кухня"
    assert scene["characters"] == ["grandma", "daughter"]
    assert session["scenes_plan"][0]["characters"] == ["grandma", "daughter"]
    assert next_scene == {"start_frame_prompt": "Сад", "characters": []}

    assert handle("Солнечная кухня. Дочка в платье.")
    generate.assert_awaited_once()
    sent_prompt = generate.await_args.args[0]
    assert sent_prompt.startswith("Солнечная кухня. Дочка в платье.")
    assert "Дочка" in sent_prompt
    assert "одежду из промпта" in sent_prompt
    assert b"daughter-reference" in generate.await_args.kwargs["reference_images"]
    assert selected_image_bytes_for_video(scene, kind="start") == b"generated"
    assert "одежду из промпта" in _image_approval_text(scene, 1, 2)


def test_closing_character_picker_returns_to_prompt_input_without_changes(monkeypatch, tmp_path):
    reference = tmp_path / "hero.png"
    reference.touch()
    project_catalog = Mock(return_value=([
        {"id": "vasily", "display_name": "Василий", "asset_uri": reference.as_uri()},
    ], None))
    monkeypatch.setattr("app.project_profiles.project_story_characters", project_catalog)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    scene = {"start_frame_prompt": "Утро", "characters": []}
    session = {"selected_project_key": "discipline", "production": {"json_plan": [scene]}}

    async def open_and_close():
        for text in ("ПРОМПТ:", "Добавить персонажа"):
            assert await media._handle_waiting_scene_media_state(
                update, SimpleNamespace(), chat_id=1, session=session, text=text,
            )
        assert media.scene_media_keyboard_snapshot(session).rows == (("Василий",), ("Закрыть список",))
        for text in ("Дочка", "Закрыть список"):
            assert await media._handle_waiting_scene_media_state(
                update, SimpleNamespace(), chat_id=1, session=session, text=text,
            )

    asyncio.run(open_and_close())

    project_catalog.assert_called_once_with("discipline")
    assert scene == {"start_frame_prompt": "Утро", "characters": []}
    assert media.scene_media_keyboard_snapshot(session).state == "scene_media.input.start_prompt_input"


def test_guest_frame_keyboard_has_no_project_character_picker(monkeypatch):
    project_catalog = Mock()
    monkeypatch.setattr("app.project_profiles.project_story_characters", project_catalog)
    session = {"guest_mode": True, "production": {"json_plan": [{"start_frame_prompt": "Кухня"}]}}

    assert ("Добавить персонажа",) not in media.scene_media_keyboard_snapshot(session).rows
    project_catalog.assert_not_called()
