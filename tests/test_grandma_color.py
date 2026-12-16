import hashlib
from pathlib import Path

from app import pipeline
from app.grandma_video_prompt import build_compact_grandma_video_prompt
from app.handlers.handlers_media_scene import _scene_frame_style_prompt


def test_original_color_reference_is_kept_for_review():
    master = Path(__file__).resolve().parents[1] / "assets/color/grandma_kitchen.png"
    assert hashlib.sha256(master.read_bytes()).hexdigest() == (
        "9e7e58b1ab952c3493ee0571b430dd33982bd5fe66d5d38e4f1f66ddf83a8dee"
    )


def test_grandma_frame_palette_is_scoped_and_repeatable():
    for number in (1, 3, 5):
        scene = {"project_slug": "grandma_kitchen", "scene": number}
        prompt = _scene_frame_style_prompt("Бабушка за столом.", scene, False)
        assert _scene_frame_style_prompt(prompt, scene, False).count("warm chestnut") == 1
        assert "orange cast" in prompt
    assert "warm chestnut" not in _scene_frame_style_prompt("Hello", {}, False, project_slug="discipline")


def test_grandma_motion_keeps_color_in_both_prompt_formats(monkeypatch):
    marker = "Keep the start-frame palette"
    monkeypatch.setattr(pipeline, "_is_grandma_cat_cooking_project_scope", lambda: True)
    for lang in ("ru", "en"):
        compact = build_compact_grandma_video_prompt("Action: Smile.\nCamera: Still.", "Hi", lang)
        assert compact.count(marker) == 1
        scene = {"project_slug": "grandma_kitchen"}
        full = pipeline._ensure_scene_video_prompt_invariants("Smile.", scene, target_language=lang)
        assert pipeline._ensure_scene_video_prompt_invariants(full, scene, target_language=lang).count(marker) == 1
        assert marker not in pipeline._ensure_scene_video_prompt_invariants(
            "Smile.", {"project_slug": "discipline"}, target_language=lang,
        )
