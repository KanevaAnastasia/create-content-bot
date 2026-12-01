import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.camera_direction import kling_scene_motion_prompt, scene_camera_design, select_camera_move
from app.camera_moves import CAMERA_MOVE_BUTTON, CAMERA_MOVE_GROUPS, CAMERA_MOVES
from app.discipline_craft import format_story_camera_plan
from app.generation_store import _scene_prompt_payload, merge_scene_prompt_payload
from app.handlers import handlers_state_media, inner_boss_workflow
from app.handlers.camera_move_picker import GROUP_BACK, MENU_CLOSE, camera_menu_action
from app.handlers.handlers_media_core import _encode_b64


def test_catalogue_covers_all_source_variants():
    assert [len(moves) for moves in CAMERA_MOVE_GROUPS.values()] == [7, 6, 9, 11, 2, 5, 6]
    assert len({move.label for move in CAMERA_MOVES.values()}) == len(CAMERA_MOVES) == 46
    assert len({move.example_url for move in CAMERA_MOVES.values()}) == 46
    assert all(move.description_ru for move in CAMERA_MOVES.values())


@pytest.mark.parametrize("provider", ["kling", "veo"])
@pytest.mark.parametrize("language", ["ru", "en"])
def test_selected_direction_replaces_legacy_direction_and_preserves_prompt(provider, language):
    scene = {
        "video_prompt_raw_by_lang": {language: True},
        "prompt_meta_json": {"camera_design": {
            "framing": "Camera at desk height",
            "camera_motion": "Slow dolly out.",
            "foreground_motion": "Curtains move in the breeze.",
        }},
    }
    original = (
        f"lang:{language}\nAction at 0.8s. Approved camera movement: Slow dolly out.\n"
        "Foreground motion: Curtains move in the breeze.\n"
        "At 1s: the Hero puts down his cup."
    )
    select_camera_move(scene, "pan_left")
    first = kling_scene_motion_prompt(scene, language, original, provider=provider)
    assert first.splitlines()[1].startswith("Approved camera movement: ")
    assert CAMERA_MOVES["pan_left"].command in first
    assert "Slow dolly out." not in first
    assert first.endswith("At 1s: the Hero puts down his cup.")
    assert "Foreground motion: Curtains move in the breeze." in first
    select_camera_move(scene, "static")
    second = kling_scene_motion_prompt(scene, language, first, provider=provider)
    assert CAMERA_MOVES["pan_left"].command not in second
    assert CAMERA_MOVES["static"].command in second
    assert second == kling_scene_motion_prompt(scene, language, second, provider=provider)
    assert scene_camera_design(scene)["framing"] == "Camera at desk height"


def test_camera_selection_survives_scene_snapshot():
    scene = {"camera_design": {"camera_motion": "Pan right."}}
    select_camera_move(scene, "crane_up")
    restored = {"generation_mode": "story"}
    merge_scene_prompt_payload(restored, _scene_prompt_payload(scene))
    assert scene_camera_design(restored) == {"camera_motion": "Pan right.", "selected_move": "crane_up"}
    assert CAMERA_MOVES["crane_up"].label in format_story_camera_plan(restored)
    assert "Pan right." not in format_story_camera_plan(restored)


def test_syntax_shortening_keeps_selected_camera_ahead_of_scene(monkeypatch):
    from app import syntax_telethon_fallback

    scene = {}
    select_camera_move(scene, "crash_zoom_in")
    prompt = kling_scene_motion_prompt(scene, "ru", f"lang:ru\n{'Action. ' * 60}")
    monkeypatch.setattr(syntax_telethon_fallback, "_shorten_prompt_for_syntax_with_gemini_sync",
                        lambda _body, *, max_len: "The alarm rings.")
    prepared, shortened = syntax_telethon_fallback._prepare_prompt_for_syntax(prompt, max_len=200)
    assert shortened
    assert prepared == f"lang:ru Approved camera movement: {CAMERA_MOVES['crash_zoom_in'].command}\nThe alarm rings."


def test_picker_can_switch_groups_cancel_and_ignore_stale_buttons():
    state = {}
    assert camera_menu_action(state, "scene:0", CAMERA_MOVE_BUTTON) == "menu"
    assert camera_menu_action(state, "scene:0", next(iter(CAMERA_MOVE_GROUPS))) == "menu"
    assert camera_menu_action(state, "scene:0", GROUP_BACK) == "menu"
    assert camera_menu_action(state, "scene:0", MENU_CLOSE) == "close"
    assert not state
    assert camera_menu_action(state, "scene:0", CAMERA_MOVE_BUTTON) == "menu"
    assert camera_menu_action(state, "scene:1", CAMERA_MOVES["pan_left"].label) is None


@pytest.mark.parametrize("has_video", [False, True])
def test_shared_picker_changes_scene_without_submitting_video(monkeypatch, has_video):
    scene = {
        "video_prompt_by_lang": {"ru": "Original action.", "en": "Original action in English."},
        "video_prompt_raw_by_lang": {"ru": True, "en": True},
    }
    if has_video:
        scene["video_results_by_lang"] = {
            "ru": {"video_b64": _encode_b64(b"existing-ru")},
            "en": {"video_b64": _encode_b64(b"existing-en")},
        }
    session = {"scene_media_substep": "video_prompt", "target_languages": ["ru", "en"],
               "production": {"json_plan": [scene]}}
    generate = AsyncMock(side_effect=AssertionError("Selection must not submit a video"))
    monkeypatch.setattr(handlers_state_media, "_scene_media_video_ok", generate)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))

    async def choose():
        state = "scene_media.video.language_approval" if has_video else "scene_media.video.prompt"
        initial = handlers_state_media.scene_media_keyboard_snapshot(session)
        assert initial.state == state
        assert (CAMERA_MOVE_BUTTON,) in initial.rows
        for choice in (CAMERA_MOVE_BUTTON, next(iter(CAMERA_MOVE_GROUPS))):
            assert await handlers_state_media._handle_waiting_scene_media_state(
                update, None, chat_id=1, session=session, text=choice,
            )
            assert handlers_state_media.scene_media_keyboard_snapshot(session).state == "scene_media.video.camera_picker"
        preview = update.message.reply_text.await_args
        pan_left = CAMERA_MOVES["pan_left"]
        assert pan_left.description_ru in preview.args[0]
        assert '<a href="https://aicameramovements.com/#shot-02b">Смотреть пример</a>' in preview.args[0]
        assert preview.kwargs["parse_mode"] == "HTML"
        assert preview.kwargs["link_preview_options"].is_disabled
        assert "camera_design" not in scene
        assert await handlers_state_media._handle_waiting_scene_media_state(
            update, None, chat_id=1, session=session, text=CAMERA_MOVES["pan_left"].label,
        )
        assert handlers_state_media.scene_media_keyboard_snapshot(session).state == state

    asyncio.run(choose())
    generate.assert_not_awaited()
    assert CAMERA_MOVES["pan_left"].command in handlers_state_media._scene_video_prompt_for_language(scene, "en")
    assert scene["video_prompt_by_lang"]["en"] == "Original action in English."
    assert handlers_state_media._scene_video_bytes_for_language(scene, "ru") == (b"existing-ru" if has_video else None)
    feedback = update.message.reply_text.await_args
    expected_action = "ПЕРЕГЕНЕРИРОВАТЬ" if has_video else "«ОК»"
    assert expected_action in feedback.args[0]


@pytest.mark.parametrize("model", ["veo3_fast", "kling"])
def test_shared_generation_sends_camera_first_with_opening_frame(monkeypatch, model):
    scene = {
        "model": model, "duration_sec": 6,
        "start_frame_image_b64": _encode_b64(b"opening"),
        "video_prompt_by_lang": {"ru": "At 1s: the Hero puts down his cup."},
    }
    select_camera_move(scene, "dolly_in")
    submit = AsyncMock(return_value=b"video")
    monkeypatch.setattr(handlers_state_media, "_generate_video_bytes_with_high_load_retry", submit)
    monkeypatch.setattr(handlers_state_media, "persist_video_candidate", Mock())
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock(), reply_video=AsyncMock()))

    asyncio.run(handlers_state_media._scene_media_video_ok(
        update, session={"state": "waiting_scene_media", "target_languages": ["ru"]},
        scene=scene, idx=0, total=1,
    ))

    sent = submit.await_args.kwargs
    assert sent["prompt"].splitlines()[1] == f"Approved camera movement: {CAMERA_MOVES['dolly_in'].command}"
    assert "At 1s: the Hero puts down his cup" in sent["prompt"]
    assert sent["start_image"] == b"opening"


def test_inner_boss_camera_change_opens_review_with_previous_video_intact(monkeypatch):
    scene = {"video": "previous.mp4", "previews": {"ru": "edit.mp4"}, "approved": True,
             "video_prompt_override": "At 1s: open his eyes.", "turns": [], "body": "Открывает глаза."}
    data = {"stage": "edit", "index": 0, "scenes": [scene], "languages": ["ru"]}
    session = {inner_boss_workflow.KEY: data}
    monkeypatch.setattr(inner_boss_workflow, "_save", Mock())
    monkeypatch.setattr(inner_boss_workflow, "_show", AsyncMock())
    monkeypatch.setattr(inner_boss_workflow, "_duration", lambda *_: 4)
    monkeypatch.setattr(inner_boss_workflow, "frame_actions", lambda *_: ("", ""))
    video = AsyncMock(side_effect=AssertionError("Selection must not submit a video"))
    monkeypatch.setattr(inner_boss_workflow, "_video", video)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))

    async def choose():
        for choice in (CAMERA_MOVE_BUTTON, next(iter(CAMERA_MOVE_GROUPS))):
            await inner_boss_workflow.handle_text(update, session, choice)
        preview = update.message.reply_text.await_args
        assert CAMERA_MOVES["pan_left"].description_ru in preview.args[0]
        assert "https://aicameramovements.com/#shot-02b" in preview.args[0]
        assert "camera_design" not in scene
        await inner_boss_workflow.handle_text(update, session, CAMERA_MOVES["pan_left"].label)

    asyncio.run(choose())
    video.assert_not_awaited()
    assert scene["video"] == "previous.mp4" and scene["approved"]
    assert data["stage"] == "video_prompt"
    assert data["video_prompt_review"]["return_stage"] == "edit"
    assert data["video_prompt_review"]["text"].startswith("Approved camera movement: ")
    assert "At 1s: open his eyes." in data["video_prompt_review"]["text"]


def test_inner_boss_sends_selected_camera_prompt_and_existing_keyframes(monkeypatch, tmp_path):
    from app.handlers import handlers_media_core

    start, end = tmp_path / "start.png", tmp_path / "end.png"
    start.write_bytes(b"start")
    end.write_bytes(b"end")
    scene = {"image": str(start), "boss_image": str(end), "end_frame_mode": "upload", "turns": [],
             "video_prompt_override": "At 1s: open his eyes."}
    select_camera_move(scene, "dolly_in")
    monkeypatch.setattr(inner_boss_workflow, "_duration", lambda *_: 4)
    monkeypatch.setattr(inner_boss_workflow, "frame_actions", lambda *_: ("", ""))
    monkeypatch.setattr(inner_boss_workflow, "_target", lambda *_: tmp_path / "video.mp4")
    submit = AsyncMock(return_value=b"video")
    monkeypatch.setattr(handlers_media_core, "_generate_video_bytes_with_high_load_retry", submit)
    review = inner_boss_workflow._video_prompt_for_review(scene)

    asyncio.run(inner_boss_workflow._video(None, {}, scene, approved_prompt=review))

    sent = submit.await_args.kwargs
    assert sent["prompt"] == review
    assert sent["start_image"] == b"start"
    assert sent["end_image"] == b"end"
    assert sent["kling_keyframes"]
    assert sent["audio_enabled"] is False
