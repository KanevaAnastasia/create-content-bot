import asyncio
import json

import pytest

from app import pipeline
from app import pipeline_llm_steps
from app.pipeline import (
    START_FRAME_RECIPE_VISUAL_DETAIL_RULE,
    _bind_recipe_steps,
    _extract_production_prompts,
    _normalize_production_prompts,
    _normalize_end_frame_prompt_for_stable_generation,
    _ensure_silence_video_prompt_requirements,
    _normalize_frame_prompts,
    _ensure_scene_block_len,
    _enforce_voice_lock_if_needed,
    _humanize_scene_errors,
    _should_apply_voice_lock,
    _speaker_voice_params,
    _tts_payload_for_scene,
    append_veo3_video_framing_constraints,
    generate_frame_prompts_for_approval,
    generate_full_production,
    generate_recipe_from_source_text,
    generate_recipe_full_text,
    generate_recipe_steps,
    generate_viral_concept_brief,
    generate_script,
)
from app.generation_modes import GENERATION_MODE_LONG


@pytest.fixture(autouse=True)
def skip_random_neighbor_cat_casting(monkeypatch):
    from app.character_catalog import maybe_choose_romantic_subplot

    monkeypatch.setattr(
        pipeline_llm_steps, "maybe_choose_romantic_subplot",
        lambda: maybe_choose_romantic_subplot(random_fn=lambda: 0.9),
    )


def _long_scene(scene: int, *, model: str = "veo3_fast", action: str | None = None) -> dict:
    return {
        "scene": scene,
        "model": model,
        "duration_sec": 4 if model.startswith("kling") else 8,
        "aspect_ratio": "16:9",
        "shot_type": "close-up",
        "characters": ["grandma", "cat"],
        "action": action or f"Подробный шаг рецепта {scene}",
        "recipe_step": action or f"Подробный шаг рецепта {scene}",
        "visual_description": action or f"Подробный шаг рецепта {scene}",
        "continuity_anchors": ["миска", "доска", "рыжий кот"],
        "continuity_state": f"Состояние блюда {scene}",
        "text": "" if model.startswith("kling") else f"Показываю шаг {scene} подробно.",
        "speech_plan": [] if model.startswith("kling") else [{"speaker": "grandma", "text": f"Показываю шаг {scene} подробно."}],
    }


def test_recipe_scene_plan_waits_longer_without_resubmitting_read_timeout(monkeypatch):
    from unittest.mock import Mock

    from requests.exceptions import ReadTimeout

    from app import llm_utils

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("TEXT_LLM_PROVIDER", "openai")
    monkeypatch.setattr(llm_utils, "selected_text_model", lambda: None)
    monkeypatch.setattr(llm_utils, "submit_llm", lambda fn, **kwargs: fn())
    monkeypatch.setattr(llm_utils.time, "sleep", lambda _: None)
    post = Mock(side_effect=ReadTimeout("read timeout"))
    monkeypatch.setattr(llm_utils.requests, "post", post)

    with pytest.raises(ReadTimeout):
        asyncio.run(pipeline.generate_scenes_plan("Пирог", full_recipe_text="Замесить тесто и испечь."))

    assert post.call_count == 1
    assert post.call_args.kwargs["timeout"] == (15, 1000)


def test_generate_scenes_plan_long_mode_keeps_24_horizontal_veo_scenes(monkeypatch):
    scenes = [
        _long_scene(1, action="Аппетитная презентация готового блюда на тарелке."),
        _long_scene(2, action="Показываем все ингредиенты которые понадобятся для рецепта."),
        *[_long_scene(i) for i in range(3, 25)],
    ]

    async def fake_gemini_text(_prompt: str, **_kwargs) -> str:
        return json.dumps(scenes, ensure_ascii=False)

    monkeypatch.setattr(pipeline_llm_steps, "gemini_text", fake_gemini_text)
    out = asyncio.run(
        pipeline.generate_scenes_plan(
            "пирог",
            full_recipe_text="Ингредиенты: мука, яйца, сахар. Нарезать, смешать, испечь и подать.",
            generation_mode=GENERATION_MODE_LONG,
            viral_concept_brief={},
        )
    )

    plan = out["json_plan"]
    assert len(plan) == 24
    assert sum(1 for scene in plan if scene["model"] == "veo3_fast") == 24
    assert {scene["duration_sec"] for scene in plan} == {8}
    assert {scene["aspect_ratio"] for scene in plan} == {"16:9"}
    assert "готов" in plan[0]["action"].lower()
    assert "ингредиент" in plan[1]["action"].lower()


def test_generate_full_production_long_mode_preserves_kling_insert(monkeypatch):
    scenes = [
        _long_scene(1, action="Аппетитная презентация готового блюда."),
        _long_scene(2, model="kling_3_0", action="Макро нарезка лука кубиком."),
    ]

    def fake_gemini(_prompt: str, **_kwargs) -> str:
        return json.dumps(
            {
                "prompts": [
                    {
                        "start_frame_prompt_ru": "Горизонтальный кадр готового блюда.",
                        "end_frame_prompt_ru": "пусто",
                        "video_prompt_en": "8-second Veo clip. CHARACTERS SPEAKS: Показываю готовое блюдо подробно.",
                    },
                    {
                        "start_frame_prompt_ru": "Горизонтальный макро кадр нарезки лука.",
                        "end_frame_prompt_ru": "пусто",
                        "video_prompt_en": "4-second Kling 3.0 close-up insert of onion dice falling from the knife.",
                    },
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(pipeline, "gemini_generate_sync", fake_gemini)
    out = asyncio.run(
        generate_full_production(
            scenes,
            generation_mode=GENERATION_MODE_LONG,
            target_languages=["ru", "en"],
        )
    )

    plan = out["json_plan"]
    assert plan[0]["model"] == "veo3_fast"
    assert plan[0]["duration_sec"] == 8
    assert plan[0]["aspect_ratio"] == "16:9"
    assert list(plan[0]["video_prompt_by_lang"]) == ["ru"]
    assert "CHARACTERS SPEAKS" in plan[0]["video_prompt"]
    assert plan[1]["model"] == "kling_3_0"
    assert plan[1]["duration_sec"] == 4
    assert plan[1]["text"] == ""
    assert plan[1]["speech_plan_by_lang"] == {"ru": []}
    assert "No dialogue" in plan[1]["video_prompt"]


def test_generate_recipe_steps_prompt_states_length_is_model_only(monkeypatch):
    captured: list[str] = []

    def fake_gemini(prompt: str, **_kwargs) -> str:
        captured.append(prompt)
        return json.dumps(
            [f"нарезать овощи мелко шаг номер {i} подробно" for i in range(1, 5)],
            ensure_ascii=False,
        )

    monkeypatch.setattr(pipeline, "get_recipe_steps", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "set_recipe_steps", lambda *a, **k: None)
    monkeypatch.setattr("app.pipeline.gemini_generate_sync", fake_gemini)
    out = asyncio.run(generate_recipe_steps("салат", dish_name="салат"))
    assert len(out) == 4
    assert captured and "не дополняют" in captured[0]
    assert "не валидирует" in captured[0]


def test_build_concepts_prompt_requests_simple_and_viral_sets():
    prompt = pipeline_llm_steps.build_concepts_prompt("ужин за 15 минут", "", [])
    assert "2–3 концепта" in prompt
    assert "максимально простым рецептом" in prompt
    assert "простыми, доступными ингредиентами" in prompt
    assert "2–3 максимально виральных концепта" in prompt
    assert pipeline_llm_steps.RUSSIAN_YO_RULE not in prompt


def test_speaker_voice_params_profiles():
    assert _speaker_voice_params("grandma")["voice_profile"] == "grandma_ru_warm_70yo"
    assert _speaker_voice_params("grandfather")["voice_profile"] == "male_ru_adult_calm"
    assert _speaker_voice_params("grandson")["voice_profile"] == "male_ru_child_bright"
    assert _speaker_voice_params("granddaughter")["voice_profile"] == "female_ru_child_soft"
    assert _speaker_voice_params("unknown")["voice_profile"] == "ru_neutral_default"


def test_tts_payload_native_and_elevenlabs(monkeypatch):
    native = _tts_payload_for_scene({"voice_provider": "native", "text": "привет"})
    assert native["provider"] == "native"
    assert native["voice_profile"] == "native_scene_voice"

    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "voice123")
    el = _tts_payload_for_scene({"voice_provider": "elevenlabs", "text": "привет", "characters": ["grandma"]})
    assert el["provider"] == "elevenlabs"
    assert el["voice_id"] == "voice123"
    assert "speaker_profiles" in el


def test_tts_payload_keeps_multi_speaker_dialogue(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "voice123")
    payload = _tts_payload_for_scene(
        {
            "voice_provider": "elevenlabs",
            "text": "ммм очень вкусно [пауза] одна сковорода и ужин готов",
            "characters": ["grandma", "cat", "grandfather"],
            "dialogue_mode": "multi",
            "dialogue": [
                {"speaker": "grandfather", "text": "Ммм, вот это я понимаю, настоящий ужин!"},
                {"speaker": "grandma", "text": "Одна сковорода и вкуснейшее жаркое на всю неделю готово."},
            ],
        }
    )
    assert payload["dialogue_mode"] == "multi"
    assert payload["speaking_characters_order"] == ["grandfather", "grandma"]
    assert payload["dialogue_ru"][0]["speaker"] == "grandfather"


def test_dialogue_feedback_hint_keeps_anthropomorphic_ingredient_dialogue():
    hint = pipeline_llm_steps._dialogue_feedback_hint(
        "В первой сцене нужен конечный кадр, начинается крупно как клубника разговаривает "
        "с бананом в офисе и банан говорит клубнике: может сбежим сегодня и дальше "
        "отдаляется кадр. Бабушка говорит: сомневаюсь и включает блендер. "
        "Сегодня у нас бананово-клубничный коктейль! И внук отпивает из стакана и говорит: Ммм, как вкусно!"
    )

    assert hint == {
        "scene": 1,
        "dialogue_mode": "multi",
        "dialogue": [
            {"speaker": "banana", "text": "может сбежим сегодня"},
            {"speaker": "grandma", "text": "сомневаюсь"},
            {"speaker": "grandson", "text": "Ммм, как вкусно!"},
        ],
    }


def test_tts_payload_keeps_ingredient_speakers_when_present(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "voice123")
    payload = _tts_payload_for_scene(
        {
            "voice_provider": "elevenlabs",
            "text": "может сбежим сегодня [пауза] сомневаюсь [пауза] ммм как вкусно",
            "characters": ["grandma", "cat", "banana", "strawberry", "grandson"],
            "dialogue_mode": "multi",
            "dialogue": [
                {"speaker": "banana", "text": "может сбежим сегодня"},
                {"speaker": "grandma", "text": "сомневаюсь"},
                {"speaker": "grandson", "text": "Ммм, как вкусно!"},
            ],
        }
    )

    assert payload["speaking_characters_order"] == ["banana", "grandma", "grandson"]
    assert payload["speaker_profiles"]["banana"]["voice_profile"] == "ru_neutral_default"
    assert payload["speaker_profiles"]["grandson"]["voice_profile"] == "male_ru_child_bright"


def test_humanize_scene_errors():
    errs = _humanize_scene_errors(["scene_2: no_food", "banned_abstraction"])
    assert "сцена 2: не видно еды/ингредиентов" in errs
    assert "абстрактные формулировки в сценах" in errs


def test_humanize_scene_errors_new_contract_rules():
    errs = _humanize_scene_errors(
        [
            "scene_1: first_scene_hook_missing",
            "scene_1: first_scene_dish_name_missing",
            "scene_4: final_presentation_missing",
        ]
    )
    assert "сцена 1: в первой сцене нет хука" in errs
    assert "сцена 1: в первой сцене не названо, что готовим" in errs
    assert "сцена 4: в финальной сцене нет презентации блюда" in errs


def test_should_apply_voice_lock_conditions():
    assert _should_apply_voice_lock({"model": "veo3_fast", "text": ""}) is True
    assert _should_apply_voice_lock({"model": "kling", "voice_needed": True, "text": ""}) is True
    assert _should_apply_voice_lock({"model": "kling", "voice_needed": False, "text": "реплика"}) is True
    assert _should_apply_voice_lock({"model": "kling", "voice_needed": False, "text": ""}) is False


def test_enforce_voice_lock_if_needed():
    plain = "fixed camera, clean kitchen"
    out = _enforce_voice_lock_if_needed(plain, {"model": "veo3_fast"})
    assert "voice_lock_full:" in out

    same = _enforce_voice_lock_if_needed(out, {"model": "veo3_fast"})
    assert same.count("voice_lock_full:") == 1

    no_need = _enforce_voice_lock_if_needed(plain, {"model": "kling", "voice_needed": False, "text": ""})
    assert no_need == plain


def test_append_veo3_video_framing_constraints_idempotent_for_veo3():
    scene = {"model": "veo3_fast"}
    once = append_veo3_video_framing_constraints("kitchen close-up", scene)
    assert "veo3_framing:" in once.lower()
    assert "preserve the approved framing" in once.lower()
    assert "medium-close shot" not in once.lower()
    assert "veo3_cartoon_character_rule:" not in once.lower()
    assert "kitchen_physics_rule:" not in once.lower()
    twice = append_veo3_video_framing_constraints(once, scene)
    assert twice == once


def test_append_veo3_video_framing_constraints_skips_non_veo_model():
    scene = {"model": "kling", "voice_needed": False, "text": ""}
    out = append_veo3_video_framing_constraints("wide shot", scene)
    assert out == "wide shot"
    assert "veo3_framing" not in out.lower()


def test_veo_framing_respects_fixed_camera_even_in_saved_prompts():
    scene = {"model": "veo3_fast"}
    prompt = "Locked camera on the hands and bowl."
    legacy = (
        "veo3_framing: close-up shot only, meaning tight food-first waist-up composition; "
        "accurate lip sync with the spoken Russian speech; camera angle and framing evolve during the clip "
        "(subtle reframing, angle shifts, or gentle camera movement) "
        "— avoid one locked static tripod angle for the entire take."
    )
    for seed in (prompt, f"{prompt} {legacy}"):
        result = append_veo3_video_framing_constraints(seed, scene)
        assert result.startswith(prompt)
        assert "close-up shot only" not in result
        assert "preserve the approved framing" in result
        assert "evolve during the clip" not in result
        assert append_veo3_video_framing_constraints(result, scene) == result


def test_append_veo3_video_framing_constraints_replaces_old_medium_framing():
    scene = {"model": "veo3_fast"}
    old = "camera moves. veo3_framing: close-up to medium-close shot; camera evolves. CHARACTERS SPEAKS: привет"
    out = append_veo3_video_framing_constraints(old, scene)

    assert out.lower().count("veo3_framing:") == 1
    assert "preserve the approved framing" in out.lower()
    assert "close-up to medium-close" not in out.lower()
    assert "CHARACTERS SPEAKS: привет" in out


def test_append_veo3_video_framing_constraints_adds_cooking_cast_rule_by_default(monkeypatch):
    monkeypatch.delenv("CONTENT_FABRIC_PROJECT_SCOPE", raising=False)
    out = append_veo3_video_framing_constraints("close-up kitchen", {"model": "veo3_fast"})
    assert "veo3_cast_rule:" in out.lower()
    assert "veo3_cat_count_rule:" in out.lower()
    assert "exactly one orange cat identity in frame" in out.lower()
    assert "different cat identities may appear together" in out.lower()
    assert "grandmother and exactly one orange cartoon cat are mandatory" in out.lower()
    assert "exactly one orange cartoon cat are mandatory" in out.lower()
    assert "character_identity_rule:" not in out.lower()
    assert "Зая" not in out
    assert "Маркиз" not in out
    assert "cartoon grandmother" not in out
    assert "veo3_cartoon_character_rule:" not in out.lower()


def test_recipe_visual_rules_cover_cutting_and_stovetop_physics():
    assert "для каждого такого ингредиента" in START_FRAME_RECIPE_VISUAL_DETAIL_RULE
    assert "полукольца" in START_FRAME_RECIPE_VISUAL_DETAIL_RULE
    assert "boiling, simmering, frying" in pipeline.VIDEO_KITCHEN_PHYSICS_RULE
    assert "visible stovetop burner/hob" in pipeline.VIDEO_KITCHEN_PHYSICS_RULE


def test_append_veo3_video_framing_constraints_skips_cooking_cast_rule_for_other_scope(monkeypatch):
    monkeypatch.setenv("CONTENT_FABRIC_PROJECT_SCOPE", "travel_blog")
    out = append_veo3_video_framing_constraints("close-up kitchen", {"model": "veo3_fast"})
    assert "veo3_framing:" in out.lower()
    assert "veo3_cast_rule:" not in out.lower()
    assert "veo3_cartoon_character_rule:" not in out.lower()
    assert "kitchen_physics_rule:" not in out.lower()


def test_finalize_scene_video_prompt_adds_voice_lock_and_veo_framing():
    scene = {"model": "veo3_fast", "text": "реплика сцены"}
    out = pipeline._finalize_scene_video_prompt("close-up kitchen", scene)
    assert "voice_lock_full:" in out
    assert "voice_lock_full_grandma:" in out
    assert "veo3_framing:" in out.lower()
    assert "preserve the approved framing" in out.lower()
    assert "medium-close shot" not in out.lower()
    assert "exactly one orange cat identity in frame" in out.lower()
    assert "cartoon cat" in out
    assert "no on-screen text or subtitles" in out.lower()
    assert "no background music" in out.lower()
    assert "kitchen_physics_rule:" not in out.lower()
    assert out.startswith(
        pipeline._enforce_voice_lock_if_needed("close-up kitchen", scene)
    )


def test_append_veo3_video_framing_constraints_adds_white_cat_rule_from_scene_characters(monkeypatch):
    monkeypatch.delenv("CONTENT_FABRIC_PROJECT_SCOPE", raising=False)
    scene = {"model": "veo3_fast", "characters": ["grandma", "cat", "zaya"]}
    out = append_veo3_video_framing_constraints("close-up kitchen", scene)
    assert "exactly one white cat identity in frame" in out.lower()
    assert "black-and-white cat in frame" not in out.lower()


def test_append_veo3_video_framing_constraints_adds_white_cat_rule_from_start_frame(monkeypatch):
    monkeypatch.delenv("CONTENT_FABRIC_PROJECT_SCOPE", raising=False)
    scene = {"model": "veo3_fast", "start_frame_prompt_ru": "Белая кошка выглядывает из-за окна."}
    out = append_veo3_video_framing_constraints("close-up kitchen", scene)
    assert "exactly one white cat identity in frame" in out.lower()


def test_append_veo3_video_framing_constraints_adds_markiz_rule_from_scene_or_start_frame(monkeypatch):
    monkeypatch.delenv("CONTENT_FABRIC_PROJECT_SCOPE", raising=False)
    by_scene = append_veo3_video_framing_constraints(
        "close-up kitchen",
        {"model": "veo3_fast", "characters": ["grandma", "cat", "markiz"]},
    )
    by_frame = append_veo3_video_framing_constraints(
        "close-up kitchen",
        {"model": "veo3_fast", "start_frame_prompt_ru": "Черно-белый кот сидит за окном."},
    )
    assert "exactly one black-and-white cat identity in frame" in by_scene.lower()
    assert "exactly one black-and-white cat identity in frame" in by_frame.lower()


def test_pipeline_llm_steps_initial_plan_keeps_full_scene_rules():
    p = pipeline_llm_steps.build_scenes_plan_payload(
        "сырники",
        "творог яйца мука",
        "больше хука",
        [],
        ["kitchen"],
    )
    assert p["feedback"] == "больше хука"
    assert p["dialogue_feedback_hint"] == {}
    assert p["previous_scenes"] == []
    assert "ingredient_source_of_truth_rule" in p["requirements"]
    assert "when useful for cooking or a two-shot" in p["requirements"]["frame_framing_rule"]
    prompt = pipeline_llm_steps.build_scenes_plan_prompt(p)
    assert "INGREDIENT SOURCE OF TRUTH" in prompt
    assert "Не добавляй продукты" in prompt
    assert "больше хука" in prompt
    assert "previous_scenes" in prompt
    assert "speech_first_person_pov" in prompt
    assert "первого лица" in prompt
    assert "моя бабушка" in prompt
    assert "бабушка научила" in prompt
    assert "Готовка по рецепту" in prompt
    assert "начинается строго со СЦЕНЫ 2" in prompt
    assert "режим РЕДАКТИРОВАНИЯ" in prompt
    assert "must explicitly answer that missing point" in prompt
    assert "нельзя терять ни один предыдущий пункт" in prompt
    assert "romantic_drama_subplot" in prompt
    assert "CHARACTER KEYS AND SHORT DESCRIPTIONS" in prompt
    assert "payload.character_short_descriptions" in prompt
    assert "Черно-белый кот может быть ТОЛЬКО ЗА ОКНОМ, снаружи кухни." in prompt
    assert "белая кошка не закреплена за одной точкой кадра" in prompt
    assert "Не привязывай белую кошку по умолчанию к позиции за окном" in prompt
    assert "CAT COUNT RULE" in prompt
    assert "Не создавай дополнительных котов" in prompt
    assert "FAMILY CAST RULE" in prompt
    assert "dish_audience_type=child" in prompt
    assert "dish_audience_type=male" in prompt
    assert "dish_audience_type=neutral" in prompt
    assert pipeline_llm_steps.RUSSIAN_YO_RULE in prompt
    assert "Не добавляй лишних персонажей" in prompt
    assert "когда важен отклик кота, держи в кадре его лицо или лапы" in prompt
    assert "не вставляй в результат громоздкие служебные метки" in prompt
    assert "подробные описания внешности" in prompt
    assert "ВЕСЬ ролик" in prompt
    assert "ТЫ САМ придумываешь" in prompt
    assert "ОСМЫСЛЕННОЙ" in prompt
    assert "хэппи-энд" in prompt
    assert "happy_end" in prompt
    assert "romantic_drama_episode" in prompt
    assert pipeline_llm_steps.FINAL_SCENE_SUBSCRIBE_CTA in prompt
    assert pipeline_llm_steps.FINAL_SCENE_SUBSCRIBE_CTA_VEO3 in prompt
    assert "dialogue_mode" in prompt
    assert "dialogue" in prompt


def test_pipeline_llm_steps_payload_extracts_dialogue_feedback_hint():
    p = pipeline_llm_steps.build_scenes_plan_payload(
        "жаркое",
        "мясо картошка специи",
        'Пусть в первой сцене будет диалог, дедушка будет "Ммм, вот это я понимаю, настоящий ужин!" И бабушка: "Одна сковорода и вкуснейшее жаркое на всю неделю готово"',
        [],
        ["kitchen"],
    )
    hint = p["dialogue_feedback_hint"]
    assert hint["scene"] == 1
    assert hint["dialogue_mode"] == "multi"
    assert hint["dialogue"][0]["speaker"] == "grandfather"
    assert hint["dialogue"][1]["speaker"] == "grandma"


def test_scenes_payload_can_enable_romantic_drama(monkeypatch):
    monkeypatch.setattr(
        pipeline_llm_steps,
        "maybe_choose_romantic_subplot",
        lambda: {
            "enabled": True,
            "characters": ["zaya", "markiz"],
            "brief": "",
            "zaya_timosha_arc": "",
            "markiz_arc": "",
        },
    )
    payload = pipeline_llm_steps.build_scenes_plan_payload("пирог", "замесить и испечь", "", [])

    assert payload["romantic_drama_subplot"]["enabled"] is True
    assert payload["romantic_drama_subplot"]["characters"] == ["zaya", "markiz"]
    assert "character_descriptions" not in payload
    assert payload["character_short_descriptions"]["cat"] == "рыжий кот"


def test_sponsored_scenes_payload_does_not_draw_for_romantic_drama(monkeypatch):
    def unexpected_draw():
        raise AssertionError("A sponsored episode must not add neighbor cats by chance")

    monkeypatch.setattr(pipeline_llm_steps, "maybe_choose_romantic_subplot", unexpected_draw)
    payload = pipeline_llm_steps.build_scenes_plan_payload(
        "пирог", "замесить и испечь", "", [], sponsored_content=True,
    )

    assert payload["romantic_drama_subplot"]["enabled"] is False
    assert payload["romantic_drama_subplot"]["characters"] == []


def test_scene_planner_keeps_neighbor_cat_requested_in_generation_comment(monkeypatch):
    scenes = [
        {"scene": index, "characters": ["grandma", "cat", "zaya"], "action": "Бабушка подаёт пирог. Белая кошка подходит к рыжему коту.", "text": "Я пеку пирог."}
        for index in range(1, 4)
    ]

    async def fake_model(_prompt, **_kwargs):
        return json.dumps(scenes, ensure_ascii=False)

    monkeypatch.setattr(pipeline_llm_steps, "gemini_text", fake_model)
    plan = asyncio.run(pipeline.generate_scenes_plan(
        "пирог", full_recipe_text="Испечь пирог.", generation_comment="Добавь Заю.",
    ))
    assert plan["romantic_drama_subplot"]["characters"] == ["zaya"]
    assert all("zaya" in scene["characters"] for scene in plan["json_plan"])


def test_scene_planner_removes_markiz_when_the_draw_selects_only_zaya(monkeypatch):
    scenes = [
        {
            "scene": index, "characters": ["grandma", "cat", "zaya", "markiz"],
            "action": "Бабушка подаёт пирог. Маркиз выглядывает из-за окна.",
            "text": "Я пеку пирог.",
            "romantic_drama_episode": {"markiz_arc": "Маркиз наблюдает из-за окна."},
        }
        for index in range(1, 4)
    ]

    async def fake_model(_prompt, **_kwargs):
        return json.dumps(scenes, ensure_ascii=False)

    monkeypatch.setattr(pipeline_llm_steps, "gemini_text", fake_model)
    monkeypatch.setattr(pipeline_llm_steps, "maybe_choose_romantic_subplot",
                        lambda: {"enabled": True, "characters": ["zaya"]})
    plan = asyncio.run(pipeline.generate_scenes_plan("пирог", full_recipe_text="Испечь пирог."))
    assert plan["romantic_drama_subplot"]["characters"] == ["zaya"]
    assert all(scene["characters"] == ["grandma", "cat", "zaya"] for scene in plan["json_plan"])
    assert all("Бабушка подаёт пирог" in scene["action"] for scene in plan["json_plan"])
    assert "черно-белый кот" not in json.dumps(plan["json_plan"], ensure_ascii=False).lower()
    assert len({scene["romantic_drama_beat"] for scene in plan["json_plan"]}) == 3


def test_generate_scenes_plan_keeps_drama_in_data_not_approval_text(monkeypatch):
    scenes_payload = [
        {
            "scene": i + 1,
            "shot_type": "closeup",
            "characters": ["grandma", "cat", "zaya", "markiz"],
            "action": f"действие {i+1} с едой",
            "text": "я мешАю [пауза] аккурАтно",
            "duration_sec": 6,
            "model": "veo3_fast",
            "voice_needed": True,
            "has_lipsync": True,
            "romantic_drama_episode": {
                "brief": "Маркиз ревнует к ложке, которую Зая похвалила у Тимоши.",
                "zaya_timosha_arc": "Тимоша старается показать Зае, что он аккуратный помощник у миски.",
                "markiz_arc": "Маркиз весь ролик пытается встать ближе к Зае и миске.",
                "happy_end": "Зая и Тимоша радуются у окна, а Маркиз спокойно улыбается снаружи.",
            },
            "romantic_drama_beat": f"beat {i+1}",
        }
        for i in range(4)
    ]

    monkeypatch.setattr(
        pipeline_llm_steps,
        "maybe_choose_romantic_subplot",
        lambda: {
            "enabled": True,
            "characters": ["zaya", "markiz"],
            "brief": "",
            "zaya_timosha_arc": "",
            "markiz_arc": "",
            "episode_rule": "whole episode",
        },
    )
    monkeypatch.setattr(pipeline, "get_scenes_plan", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "set_scenes_plan", lambda *a, **k: None)
    async def _fake_gemini_text(_prompt: str, **_kwargs) -> str:
        return json.dumps(scenes_payload, ensure_ascii=False)

    monkeypatch.setattr("app.pipeline_llm_steps.gemini_text", _fake_gemini_text)

    out = asyncio.run(pipeline.generate_scenes_plan("пирог", full_recipe_text="замесить и испечь"))

    assert out["romantic_drama_subplot"]["enabled"] is True
    assert out["romantic_drama_subplot"]["brief"] == "черно-белый кот ревнует к ложке, которую белая кошка похвалила у рыжего кота."
    assert "Драма с персонажем: белая кошка - да" not in out["text_plan"]
    assert "Дополнительный соседский кот: черно-белый кот - да" not in out["text_plan"]
    assert "черно-белый кот ревнует к ложке" not in out["text_plan"]
    assert "рыжий кот + белая кошка" not in out["text_plan"]
    assert out["romantic_drama_subplot"]["happy_end"] == "белая кошка и рыжий кот радуются у окна, а черно-белый кот спокойно улыбается снаружи."
    assert "Хэппи-энд: белая кошка и рыжий кот радуются у окна" not in out["text_plan"]
    assert "Зая" not in out["text_plan"]
    assert "Маркиз" not in out["text_plan"]
    assert "Сквозное правило" not in out["text_plan"]
    assert out["text_plan"].startswith("Сцена 1\n\n")
    assert "В кадре:" in out["text_plan"]


def test_generate_scenes_plan_infers_and_keeps_zaya_drama_from_refine(monkeypatch):
    scenes_payload = [
        {
            "scene": i + 1,
            "shot_type": "closeup",
            "characters": ["grandma", "cat"] if i == 0 else ["grandma", "cat", "zaya"],
            "action": f"действие {i+1} с едой",
            "text": "я мешАю [пауза] аккурАтно",
            "duration_sec": 6,
            "model": "veo3_fast",
            "voice_needed": True,
            "has_lipsync": True,
            "romantic_drama_episode": {
                "brief": "Зая ждёт знак внимания от Тимоши у окна.",
                "zaya_timosha_arc": "Тимоша старается впечатлить Заю аккуратной готовкой.",
                "markiz_arc": "",
                "happy_end": "Зая и Тимоша радуются вместе у окна.",
            },
        }
        for i in range(4)
    ]

    monkeypatch.setattr(pipeline, "get_scenes_plan", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "set_scenes_plan", lambda *a, **k: None)

    async def _fake_gemini_text(_prompt: str, **_kwargs) -> str:
        return json.dumps(scenes_payload, ensure_ascii=False)

    monkeypatch.setattr("app.pipeline_llm_steps.gemini_text", _fake_gemini_text)

    out = asyncio.run(
        pipeline.generate_scenes_plan(
            "пирог",
            full_recipe_text="замесить и испечь",
            user_feedback="добавь драму с Заей",
            previous_scenes=[{"scene": 1}],
            romantic_drama_subplot={"enabled": False, "characters": []},
        )
    )

    assert out["romantic_drama_subplot"]["enabled"] is True
    assert out["romantic_drama_subplot"]["characters"] == ["zaya"]
    assert all("zaya" in scene["characters"] for scene in out["json_plan"])
    assert all(scene.get("romantic_drama_beat") for scene in out["json_plan"])


def test_generate_scenes_plan_remove_white_cat_feedback_strips_neighbor_subplot(monkeypatch):
    scenes_payload = [
        {
            "scene": 1,
            "shot_type": "closeup",
            "characters": ["grandma", "cat", "zaya", "markiz"],
            "action": "Бабушка месит тесто, белая кошка смотрит на рыжего кота, черно-белый кот ждёт за окном.",
            "text": "я мешаю тесто аккуратно",
            "duration_sec": 6,
            "model": "veo3_fast",
            "voice_needed": True,
            "has_lipsync": True,
            "romantic_drama_episode": {
                "brief": "Белая кошка ждёт знак внимания.",
                "zaya_timosha_arc": "Белая кошка смотрит на рыжего кота.",
                "markiz_arc": "Черно-белый кот ревнует за окном.",
                "happy_end": "Белая кошка улыбается рыжему коту.",
            },
            "romantic_drama_beat": "Белая кошка смотрит на рыжего кота.",
        }
    ]

    monkeypatch.setattr(pipeline, "get_scenes_plan", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "set_scenes_plan", lambda *a, **k: None)

    async def _fake_gemini_text(_prompt: str, **_kwargs) -> str:
        return json.dumps(scenes_payload, ensure_ascii=False)

    monkeypatch.setattr("app.pipeline_llm_steps.gemini_text", _fake_gemini_text)

    out = asyncio.run(
        pipeline.generate_scenes_plan(
            "пирог",
            full_recipe_text="замесить и испечь",
            user_feedback="убери белую кошку",
            previous_scenes=[
                {
                    "scene": 1,
                    "characters": ["grandma", "cat", "zaya"],
                    "action": "Бабушка месит тесто, белая кошка рядом.",
                    "romantic_drama_beat": "Белая кошка смотрит на рыжего кота.",
                }
            ],
            romantic_drama_subplot={"enabled": True, "characters": ["zaya"], "brief": "драма"},
        )
    )

    assert out["romantic_drama_subplot"]["enabled"] is False
    scene = out["json_plan"][0]
    assert "zaya" not in scene["characters"]
    assert "markiz" not in scene["characters"]
    assert "romantic_drama_beat" not in scene
    assert "romantic_drama_episode" not in scene
    assert "белая кошка" not in json.dumps(scene, ensure_ascii=False).lower()
    assert "черно-белый кот" not in json.dumps(scene, ensure_ascii=False).lower()


def test_silence_scene_feedback_pins_hook_beats_asmr_and_loop(monkeypatch):
    scenes_payload = [
        {
            "scene": idx + 1,
            "duration_sec": 4,
            "shot_type": "Extreme Close-up",
            "characters": ["grandma", "cat"],
            "action": f"generic sushi step {idx + 1}",
            "recipe_step": f"generic recipe step {idx + 1}",
            "visual_description": f"generic visual {idx + 1}",
            "sound_design": f"generic sound {idx + 1}",
        }
        for idx in range(6)
    ]
    feedback = (
        "Здесь зритель ждёт не вкус, а раскрытие узора. До разреза ролл выглядит обычным. "
        "После одного точного движения ножа внутри появляется цветная мозаика.\n\n"
        "Лучший первый кадр\n\n"
        "Нож заканчивает разрез, половинки расходятся, и на срезе появляется идеальный цветок или шахматный рисунок.\n\n"
        "Сценарий\n\n"
        "Рис рассыпается ровным слоем. Полоски огурца, авокадо, омлета, креветки и лосося укладываются как детали конструктора. "
        "Циновка закручивает ролл. Нож смачивается одной каплей воды. Следуют несколько ритмичных разрезов.\n\n"
        "ASMR\n\n"
        "Шорох нори, липкое распределение риса, хруст огурца, натяжение циновки, влажный чистый разрез ножом.\n\n"
        "Петля\n\n"
        "Круглые кусочки ролла катятся и превращаются в отдельные ингредиенты."
    )

    captured: list[str] = []

    async def _fake_gemini_text(prompt: str, **_kwargs) -> str:
        captured.append(prompt)
        return json.dumps(scenes_payload, ensure_ascii=False)

    monkeypatch.setattr("app.pipeline_llm_steps.gemini_text", _fake_gemini_text)

    out = asyncio.run(
        pipeline.generate_scenes_plan(
            "суши",
            full_recipe_text="рис, нори, огурец, авокадо, омлет, креветки и лосось",
            user_feedback=feedback,
            previous_scenes=[{"scene": 1, "action": "old"}],
            generation_mode="silence",
        )
    )

    plan = out["json_plan"]
    assert "идеальный цветок или шахматный рисунок" in plan[0]["action"]
    assert "раскрытие узора" in plan[0]["viewer_expectation"]
    assert "Рис рассыпается ровным слоем" in plan[1]["action"]
    assert "Полоски огурца" in plan[2]["action"]
    assert "Нож смачивается одной каплей воды" in plan[4]["action"]
    assert "Следуют несколько ритмичных разрезов" in plan[4]["action"]
    assert "Круглые кусочки ролла катятся" in plan[-1]["action"]
    assert all("Экстремально крупный food-first план" not in scene["action"] for scene in plan)
    assert all("Мультяшный non-realistic/Pixar-like стиль" in scene["action"] for scene in plan)
    assert all("бабушкиных рук" in scene["action"] for scene in plan)
    assert all("Pixar-like non-realistic cartoon style" in scene["silence_base_rules"] for scene in plan)
    assert all("no dialogue" in scene["silence_base_rules"] for scene in plan)
    assert all("Шорох нори" in scene["sound_design"] for scene in plan)
    assert "Базовые правила silence:" not in out["text_plan"]
    assert "Pixar-like non-realistic cartoon style" not in out["text_plan"]
    assert "Retention:" not in out["text_plan"]
    assert "Проверка первой фразы" not in out["text_plan"]
    assert "previous_scenes" in captured[0]


def test_viral_concept_brief_prompt_contract():
    prompt = pipeline_llm_steps.build_viral_concept_brief_prompt(
        concept="медовик",
        full_recipe_text="Ингредиенты: мед, мука. Собрать торт.",
        sponsored_content=True,
        brand_context="мед бренда",
    )
    assert "Viral Concept Brief" in prompt
    assert "first_frame_type" in prompt
    assert "только содержательные варианты по рецепту" in prompt
    assert "attention_technique_audit" in prompt
    assert "brand_context" in prompt
    assert "dish_audience_type" in prompt
    assert "family_cast_plan" in prompt
    assert "first_scene_dialogue_hint" in prompt


def test_generate_viral_concept_brief_fallback_on_bad_json(monkeypatch):
    async def fake_text(prompt: str) -> str:
        return "not json"

    monkeypatch.setattr(pipeline_llm_steps, "gemini_text", fake_text)
    out = asyncio.run(
        generate_viral_concept_brief(
            "медовик",
            full_recipe_text="Ингредиенты: мед, мука. Собрать торт.",
        )
    )
    assert out["main_hook"]
    assert out["hooks"]["emotional"] == []
    assert out["needs_editorial_review"] is True
    assert out["dish_audience_type"] == "neutral"
    assert out["first_scene_dialogue_hint"] is False


def test_generate_viral_concept_brief_uses_cache(monkeypatch):
    calls = {"n": 0}

    async def fake_text(prompt: str) -> str:
        calls["n"] += 1
        assert "brand-x" in prompt
        return '{"main_hook":"крючок","dish_audience_type":"neutral","first_scene_dialogue_hint":false}'

    monkeypatch.setattr(pipeline_llm_steps, "gemini_text", fake_text)

    kwargs = {
        "full_recipe_text": "Ингредиенты: cache-only-test-berries, мука. Собрать торт.",
        "sponsored_content": True,
        "brand_context": "brand-x",
        "analytics_feedback": {"retention": 7},
    }
    first = asyncio.run(generate_viral_concept_brief("cache-only-test-пирог", **kwargs))
    second = asyncio.run(generate_viral_concept_brief("cache-only-test-пирог", **kwargs))

    assert calls["n"] == 1
    assert second == first


def test_postprocess_scenes_output_adds_child_character_only_to_first_and_last_scene():
    scenes = [
        {"scene": 1, "characters": ["grandma", "cat"], "text": "корн-доги хрустят"},
        {"scene": 2, "characters": ["grandma", "cat", "grandfather"], "text": "жарим"},
        {"scene": 3, "characters": ["grandma", "cat"], "text": "подаю"},
    ]

    out = pipeline._postprocess_scenes_output(
        scenes,
        "корн-доги",
        viral_concept_brief={"dish_audience_type": "child"},
    )

    assert out[0]["characters"] == ["grandma", "cat", "grandson"]
    assert out[1]["characters"] == ["grandma", "cat"]
    assert out[2]["characters"] == ["grandma", "cat", "grandson"]


def test_postprocess_scenes_output_keeps_cat_when_child_brief_adds_grandson():
    scenes = [
        {"scene": 1, "characters": ["grandma", "grandson"], "text": "корн-доги готовы"},
        {"scene": 2, "characters": ["grandma"], "text": "жарим до хруста"},
        {"scene": 3, "characters": ["grandma", "grandson"], "text": "подаю горячими"},
    ]

    out = pipeline._postprocess_scenes_output(
        scenes,
        "корн-доги",
        viral_concept_brief={"dish_audience_type": "child"},
    )

    assert out[0]["characters"] == ["grandma", "cat", "grandson"]
    assert out[1]["characters"] == ["grandma", "cat"]
    assert out[2]["characters"] == ["grandma", "cat", "grandson"]


def test_postprocess_scenes_output_normalizes_first_scene_dialogue():
    scenes = [
        {
            "scene": 1,
            "characters": ["grandma", "cat", "grandfather"],
            "dialogue_mode": "multi",
            "dialogue": [
                {"speaker": "дедушка", "text": "Ммм, вот это я понимаю, настоящий ужин!"},
                {"speaker": "бабушка", "text": "Одна сковорода и вкуснейшее жаркое на всю неделю готово."},
            ],
            "text": "старый текст",
        },
        {"scene": 2, "characters": ["grandma", "cat"], "text": "жарим"},
        {"scene": 3, "characters": ["grandma", "cat", "grandfather"], "text": "подаю"},
    ]

    out = pipeline._postprocess_scenes_output(
        scenes,
        "жаркое",
        viral_concept_brief={"dish_audience_type": "male"},
    )

    assert out[0]["dialogue_mode"] == "multi"
    assert out[0]["dialogue"][0]["speaker"] == "grandfather"
    assert out[0]["dialogue"][1]["speaker"] == "grandma"
    assert "Ммм, вот это я понимаю, настоящий ужин!" in out[0]["text"]
    assert "[пауза]" in out[0]["text"]
    assert out[1]["dialogue_mode"] == "single"


def test_postprocess_scenes_output_adds_grandfather_only_to_first_and_last_scene():
    scenes = [
        {"scene": 1, "characters": ["grandma", "cat", "granddaughter"], "text": "шашлык готов"},
        {"scene": 2, "characters": ["grandma", "cat", "grandfather"], "text": "маринуем"},
        {"scene": 3, "characters": ["grandma", "cat"], "text": "подаю"},
    ]

    out = pipeline._postprocess_scenes_output(
        scenes,
        "шашлык",
        viral_concept_brief={"dish_audience_type": "male"},
    )

    assert out[0]["characters"] == ["grandma", "cat", "grandfather"]
    assert out[1]["characters"] == ["grandma", "cat"]
    assert out[2]["characters"] == ["grandma", "cat", "grandfather"]


def test_postprocess_scenes_output_strips_optional_family_for_neutral():
    scenes = [
        {"scene": 1, "characters": ["grandma", "cat", "granddaughter"], "text": "сырники готовы"},
        {"scene": 2, "characters": ["grandma", "cat", "grandfather"], "text": "мешаем"},
        {"scene": 3, "characters": ["grandma", "cat", "grandson"], "text": "подаю"},
    ]

    out = pipeline._postprocess_scenes_output(
        scenes,
        "сырники",
        viral_concept_brief={"dish_audience_type": "neutral"},
    )

    assert all(scene["characters"] == ["grandma", "cat"] for scene in out)


def test_generate_recipe_full_text_mocked(monkeypatch):
    def fake_gemini(prompt: str, **_kwargs) -> str:
        return "Ингредиенты: мука, вода.\n\nЗамесить тесто и испечь до готовности."

    monkeypatch.setattr("app.pipeline_llm_steps.gemini_generate_sync", fake_gemini)
    out = asyncio.run(generate_recipe_full_text("лепёшка на сковороде", dish_name="лепёшка"))
    assert "мука" in out.lower()


def test_generate_recipe_from_source_text_mocked(monkeypatch):
    captured: list[str] = []

    def fake_gemini(prompt: str, **_kwargs) -> str:
        captured.append(prompt)
        return "```text\nИнгредиенты: творог, яйцо, мука.\n\nСмешайте ингредиенты и обжарьте до румяности.\n```"

    monkeypatch.setattr("app.pipeline_llm_steps.gemini_generate_sync", fake_gemini)
    out = asyncio.run(
        generate_recipe_from_source_text(
            "длинный текст страницы с рекламой и рецептом",
            source_url="https://example.com/recipe",
        )
    )
    assert "Ингредиенты" in out
    assert "обжарьте" in out.lower()
    assert captured
    assert "ИСТОЧНИК РЕЦЕПТА (URL)" in captured[0]
    assert "ТЕКСТ ИСТОЧНИКА" in captured[0]


def test_generate_recipe_from_source_text_rejects_model_extraction_failure(monkeypatch):
    def fake_gemini(_prompt: str, **_kwargs) -> str:
        return (
            "К сожалению, я не могу извлечь рецепт из предоставленного текста, "
            "так как это сообщение об ошибке, указывающее на необходимость включить поддержку JavaScript."
        )

    monkeypatch.setattr("app.pipeline_llm_steps.gemini_generate_sync", fake_gemini)
    try:
        asyncio.run(
            generate_recipe_from_source_text(
                "Для доступа к сайту необходимо включить поддержку JavaScript.",
                source_url="https://example.com/recipe",
            )
        )
    except RuntimeError as exc:
        assert "не найден рецепт" in str(exc)
    else:
        raise AssertionError("Expected model extraction failure to be rejected")


def test_parse_video_stages_from_llm_json_and_legacy():
    j = '["один два три четыре пять шесть", "семь восемь девять десять одиннадцать двенадцать"]'
    out = pipeline._parse_video_stages_from_llm(j)
    assert len(out) == 2
    legacy = "ШАГ 1: один два три четыре пять шесть\nШАГ 2: семь восемь девять десять одиннадцать"
    out2 = pipeline._parse_video_stages_from_llm(legacy)
    assert len(out2) == 2


def test_postprocess_scenes_output_sets_recipe_step_from_text():
    scenes = [
        {
            "action": "English action only",
            "text": "рЕплика [пауза] одна",
            "model": "veo3_fast",
            "duration_sec": 4,
            "characters": ["grandma", "cat"],
            "location": "kitchen",
            "shot_type": "closeup",
        }
    ]
    out = pipeline._postprocess_scenes_output(scenes, "сырники")
    assert out[0]["recipe_step"].startswith("рЕплика [пауза] одна")
    assert out[0]["text"].startswith("рЕплика [пауза] одна")
    assert not out[0]["text"].endswith(pipeline.FINAL_SCENE_SUBSCRIBE_CTA_VEO3)
    assert out[0]["duration_sec"] == 4
    assert out[0]["action"] == "English action only"


def test_postprocess_scenes_output_keeps_final_cta_at_end_without_duplicate():
    scenes = [
        {"scene": 1, "text": "первый шаг", "model": "veo3_fast", "duration_sec": 6},
        {
            "scene": 2,
            "text": f"всё готОво [пауза] {pipeline.FINAL_SCENE_SUBSCRIBE_CTA_VEO3}",
            "model": "veo3_fast",
            "duration_sec": 8,
        },
    ]
    out = pipeline._postprocess_scenes_output(scenes, "концепт")
    assert out[-1]["text"].count(pipeline.FINAL_SCENE_SUBSCRIBE_CTA_VEO3) == 1
    assert out[-1]["text"].endswith(f"{pipeline.FINAL_SCENE_SUBSCRIBE_CTA_VEO3}.")


def test_generate_scenes_plan_with_previous_bypasses_cache(monkeypatch):
    scenes_payload = [
        {
            "scene": i + 1,
            "shot_type": "closeup",
            "characters": ["grandma", "cat"],
            "action": f"живое действие {i+1}",
            "text": "тЕплая реплика [пауза] про шаг",
            "duration_sec": 6,
            "model": "veo3_fast",
            "voice_needed": True,
            "has_lipsync": True,
        }
        for i in range(4)
    ]
    calls = {"get": 0, "set": 0}

    def _cached(*_args, **_kwargs):
        calls["get"] += 1
        return {"json_plan": [{"scene": 1, "text": "старый кэш"}], "regeneration_events": []}

    def _set(*_args, **_kwargs):
        calls["set"] += 1

    monkeypatch.setattr(pipeline, "get_scenes_plan", _cached)
    monkeypatch.setattr(pipeline, "set_scenes_plan", _set)
    monkeypatch.setattr(
        "app.pipeline_llm_steps.gemini_generate_sync",
        lambda _prompt, **_kwargs: json.dumps(scenes_payload, ensure_ascii=False),
    )

    out = asyncio.run(
        pipeline.generate_scenes_plan(
            "мороженое",
            full_recipe_text="Заморозить бананы. Взбить со сливками.",
            user_feedback="Исправь сцену 2",
            previous_scenes=[{"scene": 2, "text": "предыдущая версия"}],
        )
    )

    assert calls == {"get": 0, "set": 0}
    assert out["json_plan"][0]["text"] != "старый кэш"


def test_generate_scenes_plan_coerces_string_scene_array(monkeypatch):
    scenes_payload = [
        "показываю готовые сырники крупно",
        "смешиваю творог с яйцом и мукой",
        "обжариваю сырники до румяной корочки",
    ]

    monkeypatch.setattr(pipeline, "get_scenes_plan", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "set_scenes_plan", lambda *a, **k: None)
    monkeypatch.setattr(
        "app.pipeline_llm_steps.gemini_generate_sync",
        lambda _prompt, **_kwargs: json.dumps(scenes_payload, ensure_ascii=False),
    )

    out = asyncio.run(
        pipeline.generate_scenes_plan(
            "сырники",
            full_recipe_text="Смешать творог с яйцом и мукой. Обжарить сырники.",
            user_feedback="сделай сцены живее",
            previous_scenes=[{"scene": 1, "text": "предыдущая версия"}],
        )
    )

    assert len(out["json_plan"]) == 3
    assert all(isinstance(scene, dict) for scene in out["json_plan"])
    assert out["json_plan"][0]["text"] == "показываю готовые сырники крупно."
    assert out["json_plan"][1]["action"].startswith("смешиваю творог")


def test_generate_scenes_plan_caps_steps_to_six(monkeypatch):
    scenes_payload = [
        {
            "scene": i + 1,
            "location": "kitchen",
            "shot_type": "closeup",
            "characters": ["grandma", "cat"],
            "action": f"действие {i+1} с едой",
            "text": "я мешАю [пауза] аккурАтно",
            "duration_sec": 4,
            "model": "veo3_fast",
            "voice_needed": True,
            "has_lipsync": True,
        }
        for i in range(10)
    ]

    captured_prompt = {"text": ""}

    def _fake_gemini(prompt: str, **_kwargs) -> str:
        captured_prompt["text"] = prompt
        return json.dumps(scenes_payload, ensure_ascii=False)

    monkeypatch.setattr(pipeline, "get_scenes_plan", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "set_scenes_plan", lambda *a, **k: None)
    monkeypatch.setattr("app.pipeline_llm_steps.gemini_generate_sync", _fake_gemini)

    recipe_body = "Полный рецепт: " + "; ".join(f"шаг {i}" for i in range(1, 11))
    out = asyncio.run(
        pipeline.generate_scenes_plan("сырники", full_recipe_text=recipe_body)
    )

    assert len(out["json_plan"]) == 6
    assert "up to 125 chars for 8s ru clips" in captured_prompt["text"]
    assert "full_recipe_text" in captured_prompt["text"]
    assert "frame_framing_rule" in captured_prompt["text"]
    assert "обязательным названием блюда в `text`" in captured_prompt["text"]
    assert "MANDATORY RECIPE COVERAGE" in captured_prompt["text"]
    assert "preparation_offscreen" in captured_prompt["text"]
    assert "Use only the planned camera move" in captured_prompt["text"]


def test_normalize_production_prompts_accepts_string_items():
    prompts = ["video one", "video two"]
    out = _normalize_production_prompts(prompts, scenes_count=2, require_frames=False)
    assert out[0]["video_prompt_en"] == "video one"
    assert out[1]["video_prompt_en"] == "video two"


def test_normalize_production_prompts_fills_empty_frames_when_required():
    prompts = [{"video_prompt_en": "video only"}]
    out = _normalize_production_prompts(prompts, scenes_count=1, require_frames=True)
    assert out[0]["start_frame_prompt_ru"] == "пусто"
    assert out[0]["end_frame_prompt_ru"] == "пусто"


def test_normalize_end_frame_prompt_preserves_explicit_delta():
    assert _normalize_end_frame_prompt_for_stable_generation("В финале кот делает шаг в дом.") == "В финале кот делает шаг в дом."
    assert _normalize_end_frame_prompt_for_stable_generation("") == "пусто"


def test_extract_production_prompts_accepts_nested_production_object():
    raw = json.dumps(
        {"production": {"prompts": [{"video_prompt_en": "nested video"}]}},
        ensure_ascii=False,
    )
    out = _extract_production_prompts(raw)
    assert out == [{"video_prompt_en": "nested video"}]


def test_extract_production_prompts_accepts_top_level_array():
    raw = json.dumps(
        [
            {"video_prompt_en": "video one"},
            {"video_prompt_en": "video two"},
        ],
        ensure_ascii=False,
    )
    out = _extract_production_prompts(raw)
    assert [item["video_prompt_en"] for item in out] == ["video one", "video two"]


def test_ensure_image_prompt_framing_requirements_adds_closeup_only():
    out = pipeline._ensure_image_prompt_framing_requirements("Бабушка месит тесто", "kitchen")
    assert "Крупный план" in out
    assert "угол ракурса" not in out.lower()
    assert "способ нарезки" not in out
    assert "подробное описание видимых ингредиентов" not in out


def test_ensure_image_prompt_framing_requirements_preserves_authored_scale():
    src = "Общий план кухни, бабушка у плиты."
    out = pipeline._ensure_image_prompt_framing_requirements(src, "kitchen")
    assert out == src
    assert "угол ракурса" not in out.lower()
    assert START_FRAME_RECIPE_VISUAL_DETAIL_RULE not in out


def test_ensure_image_prompt_framing_requirements_allows_medium_plan_for_fridge_scene():
    out = pipeline._ensure_image_prompt_framing_requirements("Бабушка открывает дверцу холодильника", "fridge")
    assert "Средний план" in out
    assert "угол ракурса" not in out.lower()
    assert "Крупный план" not in out


def test_ensure_image_prompt_framing_requirements_adds_full_visibility_for_veo3():
    out = pipeline._ensure_image_prompt_framing_requirements(
        "Бабушка перемешивает тесто",
        "kitchen",
        model="veo3_fast",
    )
    assert "Лицо и голова бабушки целиком внутри кадра" in out
    assert "должна быть видна полностью" not in out
    assert "Ровно один рыжий cartoon cat обязательно есть в кадре" in out


def test_fallbacks_keep_approved_start_state_and_fixed_camera():
    scene = {
        "shot_type": "medium", "duration_sec": 6,
        "start_frame_state": "Кот смотрит на бабушкину руку, его лапа ещё на стуле.",
        "action": "Кот поднимает лапу.", "camera_design": {"planned_move": "static"},
    }
    start = pipeline._fallback_start_frame_prompt_from_scene(scene)
    video = pipeline._fallback_video_prompt_from_scene(scene)
    assert scene["start_frame_state"] in start
    assert scene["action"] not in start
    assert "Крупный план" not in start
    assert "Approved camera movement:" in video
    assert "gentle camera evolution" not in video
    assert scene["action"] in video


def test_end_delta_does_not_inherit_opening_defaults():
    delta = "Рука отпустила ручку. Книга осталась открытой."
    assert pipeline._ensure_image_prompt_framing_requirements(
        delta, model="veo3_fast", end_frame=True,
    ) == delta


def test_veo_uses_scene_project_and_canonicalizes_legacy_rule_without_losing_speech():
    scene = {"project_slug": "discipline", "model": "veo3_fast"}
    prompt = "Medium shot, camera locked. veo3_framing: close-up shot only CHARACTERS SPEAKS: Stay here."
    result = append_veo3_video_framing_constraints(prompt, scene)
    assert "Medium shot, camera locked." in result
    assert "CHARACTERS SPEAKS: Stay here." in result
    assert "close-up shot only" not in result
    assert "grandmother" not in result.casefold()


def test_ensure_image_prompt_framing_allows_fruit_only_first_moment_exception():
    out = pipeline._ensure_image_prompt_framing_requirements(
        "Крупный план: только банан и клубника разговаривают как в офисе, без бабушки и кота.",
        "kitchen",
        model="veo3_fast",
    )
    assert "Крупный план" in out
    assert "Бабушка и кот должны быть видны полностью в кадре." not in out


def test_ensure_image_prompt_framing_requirements_adds_title_safe_top_for_first_scene():
    out = pipeline._ensure_image_prompt_framing_requirements(
        "Бабушка показывает борщ",
        "kitchen",
        model="veo3_fast",
        title_safe_top=True,
    )
    assert "верхние примерно 30% кадра должны оставаться свободными" in out
    assert "Не обрезай кадр" in out
    assert "мелкие цветочные обои" in out
    assert "пустую однотонную стену" in out


def test_ensure_image_prompt_framing_requires_stove_for_cooking_pan_or_pot():
    out = pipeline._ensure_image_prompt_framing_requirements(
        "Бабушка жарит котлеты на сковороде.",
        "kitchen",
    )
    assert "обязательно стоит на видимой плите" in out
    assert "не на столе" in out


def test_ensure_image_prompt_framing_does_not_duplicate_existing_stove_placement():
    out = pipeline._ensure_image_prompt_framing_requirements(
        "Кастрюля кипит на плите, бабушка помешивает суп.",
        "kitchen",
    )
    assert "обязательно стоит на видимой плите" not in out


def test_ensure_image_prompt_framing_requirements_skips_full_visibility_for_non_veo3():
    out = pipeline._ensure_image_prompt_framing_requirements(
        "Бабушка перемешивает тесто",
        "kitchen",
        model="kling",
    )
    assert "Бабушка и кот должны быть видны полностью в кадре." not in out


def test_ensure_scene_block_len_pads_and_truncates():
    short = [{"scene": 1}]
    out_short = _ensure_scene_block_len(short, min_n=3, max_n=6)
    assert len(out_short) == 3
    assert out_short[-1]["scene"] == 1

    long = [{"scene": i} for i in range(1, 9)]
    out_long = _ensure_scene_block_len(long, min_n=3, max_n=6)
    assert len(out_long) == 6
    assert [x["scene"] for x in out_long] == [1, 2, 3, 4, 5, 6]


def test_bind_recipe_steps_binds_by_index_only():
    scenes = [{"scene": 1}, {"scene": 2}]
    steps = ["шаг один", "шаг два", "лишний шаг"]
    out = _bind_recipe_steps(scenes, steps)
    assert out[0]["recipe_step"] == "шаг один"
    assert out[1]["recipe_step"] == "шаг два"
    assert len(out) == 2


def test_normalize_frame_prompts_validates_shape_errors():
    scenes = [{"scene": 1}]
    with pytest.raises(RuntimeError, match="count mismatch"):
        _normalize_frame_prompts(scenes, [])
    with pytest.raises(RuntimeError, match="not an object"):
        _normalize_frame_prompts(scenes, ["not-an-object"])


def test_normalize_frame_prompts_adds_scene_metadata_and_framing():
    scenes = [
        {
            "scene": 1,
            "location": "kitchen",
            "shot_type": "closeup",
            "model": "veo3_fast",
            "duration_sec": 4,
            "characters": ["grandma", "cat", "zaya"],
            "romantic_drama_beat": "Белая кошка машет рыжему коту за окном",
        }
    ]
    raw = [{"start_frame_prompt_ru": "Бабушка у стола", "end_frame_prompt_ru": ""}]
    out = _normalize_frame_prompts(scenes, raw)
    assert out[0]["scene"] == 1
    assert "location" not in out[0]
    assert out[0]["characters"] == ["grandma", "cat", "zaya"]
    assert out[0]["romantic_drama_beat"] == "Белая кошка машет рыжему коту за окном"
    assert "Крупный план" in out[0]["start_frame_prompt_ru"]
    assert "Коты в начале сцены: По эпизоду «Белая кошка машет рыжему коту за окном»" in out[0]["start_frame_prompt_ru"]
    assert "Лицо и голова бабушки целиком внутри кадра." in out[0]["start_frame_prompt_ru"]
    assert "Лицо и голова бабушки целиком внутри кадра" in out[0]["start_frame_prompt_ru"]
    assert "Ровно один рыжий cartoon cat обязательно есть в кадре" in out[0]["start_frame_prompt_ru"]
    assert "верхние примерно 30% кадра должны оставаться свободными" in out[0]["start_frame_prompt_ru"]
    assert START_FRAME_RECIPE_VISUAL_DETAIL_RULE not in out[0]["start_frame_prompt_ru"]
    assert out[0]["end_frame_prompt_ru"] == "пусто"


def test_generate_frame_prompts_for_approval_builds_plan(monkeypatch):
    scene = {"scene": 1, "location": "kitchen", "shot_type": "closeup", "model": "veo3_fast", "duration_sec": 4, "romantic_drama_beat": "Белая кошка улыбается за окном"}
    captured_prompt = {"text": ""}
    model_answer = json.dumps(
        [{"start_frame_prompt_ru": "Бабушка у плиты", "end_frame_prompt_ru": "пусто"}],
        ensure_ascii=False,
    )

    def _fake_gemini(prompt: str, *, images=None, **_kwargs) -> str:
        assert images is None
        captured_prompt["text"] = prompt
        return model_answer

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    out = asyncio.run(generate_frame_prompts_for_approval([scene], "добавь света", []))
    assert "json_plan" in out
    assert len(out["json_plan"]) == 1
    assert "способ нарезки" in captured_prompt["text"]
    assert "описание блюда" in captured_prompt["text"]
    assert "подробные описания ингредиентов" in captured_prompt["text"]
    assert "romantic_drama_beat" in captured_prompt["text"]
    assert "where each cat is and where it looks before the gesture" in captured_prompt["text"]
    assert "верхние примерно 30% кадра должны оставаться свободными" in captured_prompt["text"]
    assert "не делай пустую искусственную полосу сверху" in captured_prompt["text"]
    assert "fruit-only first-moment exception" in captured_prompt["text"]
    assert "text_plan" in out
    assert '"location"' not in captured_prompt["text"]


def test_generate_frame_prompts_discards_unrequested_end_frame(monkeypatch):
    monkeypatch.setattr(
        "app.pipeline.gemini_generate_sync",
        lambda _prompt, *, images=None, **_kwargs: json.dumps(
            [
                {
                    "start_frame_prompt_ru": "Бабушка показывает пирог.",
                    "end_frame_prompt_ru": "Пирог уже разрезан.",
                }
            ],
            ensure_ascii=False,
        ),
    )
    scene = {"scene": 1, "model": "veo3_fast", "duration_sec": 4}

    out = asyncio.run(generate_frame_prompts_for_approval([scene]))

    assert out["json_plan"][0]["end_frame_prompt_ru"] == "пусто"


def test_generate_frame_prompts_for_approval_passes_reference_images(monkeypatch):
    scene = {"scene": 1, "model": "veo3_fast", "duration_sec": 4}
    captured: dict[str, object] = {}
    model_answer = json.dumps(
        [{"start_frame_prompt_ru": "Бабушка держит тарелку как на референсе", "end_frame_prompt_ru": "пусто"}],
        ensure_ascii=False,
    )

    def _fake_gemini(prompt: str, *, images=None, **_kwargs) -> str:
        captured["prompt"] = prompt
        captured["images"] = images
        return model_answer

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    out = asyncio.run(
        generate_frame_prompts_for_approval(
            [scene],
            "учти приложенные изображения",
            [],
            reference_images=[b"ref-1", b"", b"ref-2"],
        )
    )

    assert out["json_plan"][0]["start_frame_prompt_ru"]
    assert captured["images"] == [b"ref-1", b"ref-2"]
    assert "user_reference_images_count" in str(captured["prompt"])
    assert "attached user reference images" in str(captured["prompt"])


def test_generate_full_production_with_approved_frames(monkeypatch):
    prompts_obj = {"prompts": [{"video_prompt_en": "cinematic shot with Zaya watching Timosha while Markiz waits"}]}
    captured_prompt = {"text": ""}

    def _fake_gemini(prompt: str, **_kwargs) -> str:
        captured_prompt["text"] = prompt
        return json.dumps(prompts_obj, ensure_ascii=False)

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    monkeypatch.setattr("app.pipeline.target_languages_from_env", lambda: ["ru", "en"])
    async def _fake_translate(text: str, target_language: str) -> str:
        return f"{target_language}:{text}"
    monkeypatch.setattr("app.pipeline._translate_scene_text", _fake_translate)
    scenes = [{"scene": 1, "location": "kitchen", "model": "veo3_fast", "text": "реплика", "romantic_drama_beat": "Zaya машет Timosha за окном"}]
    approved = [{"start_frame_prompt_ru": "Бабушка у стола", "end_frame_prompt_ru": "пусто"}]
    out = asyncio.run(
        generate_full_production(
            scenes,
            approved,
            generation_comment="сделай больше семейного тепла",
        )
    )
    scene = out["json_plan"][0]
    assert scene["model"] == "veo3_fast"
    assert scene["voice_provider"] == "none"
    assert scene["start_frame_prompt"]
    assert "Коты в начале сцены: По эпизоду «белая кошка машет рыжий кот за окном»" in scene["start_frame_prompt"]
    assert "voice_lock_full:" in scene["video_prompt"]
    assert "title_safe_top_30:" not in scene["video_prompt"]
    assert "верхние примерно 30%" in scene["start_frame_prompt"]
    assert "Cat interaction: белая кошка машет рыжий кот за окном" in scene["video_prompt"]
    assert "Zaya" not in scene["video_prompt"]
    assert "Timosha" not in scene["video_prompt"]
    assert "Markiz" not in scene["video_prompt"]
    assert "cartoon cat" in scene["video_prompt"]
    assert set(scene["speech_by_lang"].keys()) == {"ru", "en"}
    assert set(scene["speech_plan_by_lang"].keys()) == {"ru", "en"}
    assert set(scene["speech_cues_by_lang"].keys()) == {"ru", "en"}
    assert scene["speech_budget_by_lang"]["en"]["max_chars"] < scene["speech_budget_by_lang"]["ru"]["max_chars"]
    assert set(scene["video_prompt_by_lang"].keys()) == {"ru", "en"}
    assert "speech_timing_plan:" in scene["video_prompt_by_lang"]["ru"]
    assert "speech_timing_plan:" in scene["video_prompt_by_lang"]["en"]
    assert "voice_lock_full_grandma:" in scene["video_prompt_by_lang"]["ru"]
    assert "voice_lock_full_grandma:" in scene["video_prompt_by_lang"]["en"]
    assert scene["video_approvals_by_lang"]["ru"] is False
    assert scene["video_approvals_by_lang"]["en"] is False
    assert "no background music" in captured_prompt["text"].lower()
    assert "kitchen_physics_rule" in captured_prompt["text"]
    assert "blender" in captured_prompt["text"]
    assert "do not invent extra characters" in captured_prompt["text"].lower()
    assert "Use the start/end frames as the visual source of truth" in captured_prompt["text"]
    assert "ingredient inventory" in captured_prompt["text"]
    assert "never introduce new food" in captured_prompt["text"]
    assert "Mandatory recipe coverage" in captured_prompt["text"]
    assert "preparation_offscreen" in captured_prompt["text"]
    assert "one continuous locked-camera shot" in captured_prompt["text"]
    assert "scene1_spoken_dish_name_rule" in captured_prompt["text"]
    assert "viewer must hear the dish name in the first scene" in captured_prompt["text"]
    assert "title_safe_top_30" in captured_prompt["text"]
    assert "romantic_drama_rule" in captured_prompt["text"]
    assert "character_identity_rule:" not in scene["video_prompt"]
    assert "visual_source_lock:" not in scene["video_prompt"]
    assert "Describe only motion" not in scene["video_prompt"]
    assert "character_descriptions" not in captured_prompt["text"]
    assert "Описание персонажей" not in scene["video_prompt"]
    assert START_FRAME_RECIPE_VISUAL_DETAIL_RULE not in scene["start_frame_prompt"]
    assert "Визуальные константы предметов:" not in scene["video_prompt"]
    assert '"location"' not in captured_prompt["text"]
    assert "MANDATORY GENERATION COMMENT FROM QUEUE/USER" in captured_prompt["text"]
    assert "сделай больше семейного тепла" in captured_prompt["text"]
    assert "Describe only motion, actions, speech, lipsync, reactions, camera movement" in captured_prompt["text"]


def test_generate_full_production_with_approved_frames_marks_end_frame_requested(monkeypatch):
    prompts_obj = {"prompts": [{"video_prompt_en": "4-second cozy cartoon cooking clip. CHARACTERS SPEAKS: готово"}]}

    def _fake_gemini(_prompt: str, **_kwargs) -> str:
        return json.dumps(prompts_obj, ensure_ascii=False)

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    monkeypatch.setattr("app.pipeline.target_languages_from_env", lambda: ["ru"])
    scenes = [{"scene": 1, "model": "veo3_fast", "duration_sec": 4, "text": "готово"}]
    approved = [
        {
            "start_frame_prompt_ru": "Бабушка у стола.",
            "end_frame_prompt_ru": "Кот уже держит мант во рту.",
        }
    ]

    out = asyncio.run(generate_full_production(scenes, approved, requested_end_frame_scenes=[1]))

    scene = out["json_plan"][0]
    assert scene["end_frame_requested"] is True
    assert "Кот уже держит мант" in scene["end_frame_prompt"]


@pytest.mark.parametrize("approved_frames", [None, [{"start_frame_prompt_ru": "Бабушка у плиты."}]])
def test_grandma_single_take_production_sends_compact_video_prompts(monkeypatch, approved_frames):
    from app.handlers.handlers_state_media import (
        _boost_scene_prompt_delivery, _compose_locked_video_prompt, _force_video_prompt_aspect_ratio,
    )
    from app.syntax_telethon_fallback import _prepare_prompt_for_syntax

    def fake_gemini(prompt, **kwargs):
        assert "Use the short Action and Camera format" in prompt
        return json.dumps({"prompts": [{
            "start_frame_prompt_ru": "Бабушка у плиты.",
            "end_frame_prompt_ru": "пусто",
            "video_prompt_en": (
                "Action: Grandma flips the fillet once with tongs. The cat raises a paw.\n"
                "Camera: Hold the close side view with the pan and Grandma’s full face visible."
            ),
        }]})

    async def translate(text, language):
        assert language == "en"
        return "See that crust?"

    monkeypatch.setattr("app.pipeline._is_grandma_cat_cooking_project_scope", lambda: True)
    monkeypatch.setattr("app.pipeline.gemini_generate_sync", fake_gemini)
    monkeypatch.setattr("app.pipeline._translate_scene_text", translate)
    scene = asyncio.run(generate_full_production([{
        "scene": 1, "model": "veo3_fast", "duration_sec": 8, "single_take": True,
        "characters": ["grandma", "cat"], "text": "Видишь, какая корочка?",
        "camera_design": {"planned_move": "static", "foreground_motion": "Кот поднимает лапу."},
        "performance_direction": "Сначала взгляд на щипцы.",
    }], approved_frames, target_languages=["ru", "en"]))["json_plan"][0]

    for language, phrase in {"ru": "Видишь, какая корочка?", "en": "See that crust?"}.items():
        prompt = scene["video_prompt_by_lang"][language]
        assert len(prompt) < 700
        assert prompt.count("Camera:") == 1
        assert "Approved camera movement:" not in prompt
        assert prompt.count(phrase) == 1
        assert "voice_lock_full" not in prompt and "speech_timing_plan" not in prompt
        assert "Grandma flips the fillet once with tongs." in prompt
        assert "No captions or music." in prompt
        rebuilt = _force_video_prompt_aspect_ratio(_compose_locked_video_prompt(scene, language, prompt), "9:16")
        assert rebuilt == prompt
        sent, shortened = _prepare_prompt_for_syntax(rebuilt, max_len=2000)
        assert shortened is False and sent.splitlines()[-1] == f"CHARACTERS SPEAKS: {phrase}"
        if language == "en":
            faster = _boost_scene_prompt_delivery(rebuilt, language)
            assert "natural-fast spoken delivery" in faster.splitlines()[-2]
            assert faster.splitlines()[-1] == f"CHARACTERS SPEAKS: {phrase}"
            assert _force_video_prompt_aspect_ratio(faster, "9:16") == faster


def test_generate_full_production_rejects_bad_approved_frames_count():
    scenes = [{"scene": 1}]
    with pytest.raises(RuntimeError, match="Approved frame prompts count mismatch"):
        asyncio.run(generate_full_production(scenes, []))


def test_generate_full_production_without_approved_frames_fills_placeholders(monkeypatch):
    prompts_obj = {
        "prompts": [
            {"start_frame_prompt_ru": "", "end_frame_prompt_ru": "", "video_prompt_en": "video prompt only"}
        ]
    }
    captured_prompt = {"text": ""}

    def _fake_gemini(prompt: str, **_kwargs) -> str:
        captured_prompt["text"] = prompt
        return json.dumps(prompts_obj, ensure_ascii=False)

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    monkeypatch.setattr("app.pipeline.target_languages_from_env", lambda: ["ru", "en"])
    async def _fake_translate(text: str, target_language: str) -> str:
        return f"{target_language}:{text or 'empty'}"
    monkeypatch.setattr("app.pipeline._translate_scene_text", _fake_translate)
    scenes = [{"scene": 1, "location": "kitchen", "model": "veo3_fast", "text": ""}]
    out = asyncio.run(generate_full_production(scenes, None))
    scene = out["json_plan"][0]
    assert scene["start_frame_prompt"] == "пусто"
    assert scene["end_frame_prompt"] == "пусто"
    assert scene["video_prompt"]
    assert "title_safe_top_30:" not in scene["video_prompt"]
    assert "cartoon cat" in scene["video_prompt"]
    assert "speech_by_lang" in scene
    assert "speech_plan_by_lang" in scene
    assert "speech_cues_by_lang" in scene
    assert "speech_budget_by_lang" in scene
    assert "video_prompt_by_lang" in scene
    assert "speech_timing_plan:" in scene["video_prompt_by_lang"]["ru"]
    assert "подробные описания ингредиентов" in captured_prompt["text"]
    assert "kitchen_physics_rule" in captured_prompt["text"]
    assert "Use the start/end frames as the visual source of truth" in captured_prompt["text"]
    assert "ingredient inventory" in captured_prompt["text"]
    assert "never introduce new food" in captured_prompt["text"]
    assert "title_safe_top_30" in captured_prompt["text"]
    assert "do not invent extra characters" in captured_prompt["text"].lower()
    assert '"location"' not in captured_prompt["text"]


def test_generate_full_production_without_explicit_request_discards_model_end_frame(monkeypatch):
    prompts_obj = {
        "prompts": [
            {
                "start_frame_prompt_ru": "Крупный план рыжего кота у тарелки.",
                "end_frame_prompt_ru": "Мант уже исчез с тарелки, кот виновато облизывается.",
                "video_prompt_en": "4-second cozy cartoon cooking clip. CHARACTERS SPEAKS: смотрите",
            }
        ]
    }

    def _fake_gemini(_prompt: str, **_kwargs) -> str:
        return json.dumps(prompts_obj, ensure_ascii=False)

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    monkeypatch.setattr("app.pipeline.target_languages_from_env", lambda: ["ru"])
    scenes = [{"scene": 1, "model": "veo3_fast", "duration_sec": 4, "text": "смотрите"}]

    out = asyncio.run(generate_full_production(scenes, None))

    scene = out["json_plan"][0]
    assert scene["end_frame_requested"] is False
    assert scene["end_frame_prompt"] == "пусто"


def test_generate_full_production_keeps_end_frame_only_for_explicitly_requested_scene(monkeypatch):
    prompts_obj = {
        "prompts": [
            {
                "start_frame_prompt_ru": "Бабушка показывает блюдо.",
                "end_frame_prompt_ru": "Бабушка разрезала блюдо.",
                "video_prompt_en": "4-second cozy cartoon cooking clip.",
            },
            {
                "start_frame_prompt_ru": "Кот у тарелки.",
                "end_frame_prompt_ru": "Кот уже держит кусочек.",
                "video_prompt_en": "4-second cozy cartoon cooking clip.",
            },
        ]
    }

    monkeypatch.setattr(
        "app.pipeline.gemini_generate_sync",
        lambda _prompt, **_kwargs: json.dumps(prompts_obj, ensure_ascii=False),
    )
    monkeypatch.setattr("app.pipeline.target_languages_from_env", lambda: ["ru"])
    scenes = [
        {"scene": 1, "model": "veo3_fast", "duration_sec": 4, "text": ""},
        {"scene": 2, "model": "veo3_fast", "duration_sec": 4, "text": ""},
    ]

    out = asyncio.run(generate_full_production(scenes, None, requested_end_frame_scenes=[2]))

    assert out["json_plan"][0]["end_frame_prompt"] == "пусто"
    assert out["json_plan"][0]["end_frame_requested"] is False
    assert "Кот уже держит кусочек" in out["json_plan"][1]["end_frame_prompt"]
    assert out["json_plan"][1]["end_frame_requested"] is True


def test_generate_full_production_can_add_requested_end_frame_to_approved_starts(monkeypatch):
    prompts_obj = {
        "prompts": [
            {
                "end_frame_prompt_ru": "Кот уже держит кусочек в лапах.",
                "video_prompt_en": "4-second cozy cartoon cooking clip.",
            }
        ]
    }
    monkeypatch.setattr(
        "app.pipeline.gemini_generate_sync",
        lambda _prompt, **_kwargs: json.dumps(prompts_obj, ensure_ascii=False),
    )
    monkeypatch.setattr("app.pipeline.target_languages_from_env", lambda: ["ru"])
    scenes = [{"scene": 1, "model": "veo3_fast", "duration_sec": 4, "text": ""}]
    approved = [{"start_frame_prompt_ru": "Кот смотрит на тарелку.", "end_frame_prompt_ru": "пусто"}]

    out = asyncio.run(
        generate_full_production(scenes, approved, requested_end_frame_scenes=[1], user_feedback="Нужен конец")
    )

    scene = out["json_plan"][0]
    assert "Кот уже держит кусочек" in scene["end_frame_prompt"]
    assert scene["end_frame_requested"] is True


def test_generate_full_production_without_approved_frames_falls_back_on_invalid_prompt_format(monkeypatch):
    def _fake_gemini(_prompt: str, **_kwargs) -> str:
        return "not a json production payload"

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    monkeypatch.setattr("app.pipeline.target_languages_from_env", lambda: ["ru"])
    scenes = [
        {
            "scene": 1,
            "shot_type": "closeup",
            "model": "veo3_fast",
            "duration_sec": 6,
            "text": "смотрите какие сырники",
            "action": "Бабушка показывает готовые сырники",
            "continuity_anchors": ["белая тарелка", "деревянный стол"],
            "continuity_state": "На тарелке лежат горячие сырники",
        }
    ]

    out = asyncio.run(generate_full_production(scenes, None))

    scene = out["json_plan"][0]
    assert "Бабушка показывает готовые сырники" in scene["start_frame_prompt"]
    assert scene["end_frame_prompt"] == "пусто"
    assert "6-second clip from the approved frame" in scene["video_prompt"]
    assert "CHARACTERS SPEAKS: смотрите какие сырники" in scene["video_prompt"]


def test_generate_full_production_includes_dish_visual_brief_in_prompt(monkeypatch):
    captured: dict[str, str] = {}

    def _fake_gemini(prompt: str, **_kwargs) -> str:
        captured["prompt"] = prompt
        return json.dumps(
            {
                "prompts": [
                    {
                        "start_frame_prompt_ru": "Крупный план: золотистые ромбики баурсаков полностью в кадре.",
                        "end_frame_prompt_ru": "пусто",
                        "video_prompt_en": "4-second cozy cartoon cat clip. CHARACTERS SPEAKS: баурсаки готовы",
                    }
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    monkeypatch.setattr("app.pipeline.target_languages_from_env", lambda: ["ru"])
    scenes = [{"scene": 1, "model": "veo3_fast", "duration_sec": 4, "text": "баурсаки готовы"}]
    brief = "Баурсаки: small puffy fried dough; keep the whole dish readable and not cropped."

    asyncio.run(generate_full_production(scenes, None, dish_visual_brief=brief))

    assert "DISH VISUAL BRIEF" in captured["prompt"]
    assert brief in captured["prompt"]
    assert "dish_visual_brief" in captured["prompt"]
    assert "not cropped" in captured["prompt"]
    assert "Mandatory recipe coverage" in captured["prompt"]
    assert "preparation_offscreen" in captured["prompt"]
    assert "one continuous locked-camera shot" in captured["prompt"]


def test_silence_video_prompt_requirements_do_not_duplicate_existing_rules():
    prompt = (
        "Audio enabled; natural cooking sounds only: crisp knife chopping sounds. "
        "Grandma slices onion while an orange cat watches. "
        "Pixar-like non-realistic cartoon style. "
        "4-second Kling 3.0 image-to-video shot. "
        "No dialogue, no voiceover, no subtitles, no on-screen text. "
        "Extreme close-up, food-first framing. "
        "Nostalgic rustic grandma kitchen atmosphere. "
        "No background music."
    )

    out = _ensure_silence_video_prompt_requirements(prompt, {"duration_sec": 4})

    assert out.count("4-second Kling 3.0 image-to-video shot") == 1
    assert out.count("No dialogue") == 1
    assert out.count("No audio.") == 1
    assert "Audio enabled" not in out
    assert "crisp knife chopping sounds" not in out
    assert "Only grandmother and exactly one orange cartoon cat are always present" in out


def test_silence_production_applies_final_scene_feedback_even_if_model_ignores_it(monkeypatch):
    captured: dict[str, str] = {}

    def _fake_gemini(prompt: str, **_kwargs) -> str:
        captured["prompt"] = prompt
        return json.dumps(
            {
                "prompts": [
                    {
                        "start_frame_prompt_ru": "Бабушка мешает фарш, рыжий кот рядом.",
                        "end_frame_prompt_ru": "пусто",
                        "video_prompt_en": "Grandma mixes meat while the orange cat watches.",
                    },
                    {
                        "start_frame_prompt_ru": "Бабушка ставит тарелку на стол, рыжий кот рядом.",
                        "end_frame_prompt_ru": "пусто",
                        "video_prompt_en": "Grandma places a plate on the table while the orange cat watches.",
                    },
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    scenes = [
        {"scene": 1, "model": "kling_3_0", "duration_sec": 4, "action": "мешает фарш"},
        {"scene": 2, "model": "kling_3_0", "duration_sec": 4, "action": "подаёт блюдо"},
    ]

    out = asyncio.run(
        generate_full_production(
            scenes,
            None,
            generation_mode="silence",
            target_languages=["ru"],
            user_feedback="в последней сцене крупно пюре с 2 котлетами",
            previous_enriched_scenes=[
                {"scene": 1, "start_frame_prompt": "old start", "video_prompt": "old video"}
            ],
        )
    )

    assert "previous_production_prompts" in captured["prompt"]
    assert "targeted_final_scene_feedback" in captured["prompt"]
    first, last = out["json_plan"]
    assert "пюре с 2 котлетами" not in first["start_frame_prompt"]
    assert last["display_action"] == "крупно пюре с 2 котлетами"
    assert "крупно пюре с 2 котлетами" in last["start_frame_prompt"]
    assert "крупно пюре с 2 котлетами" in last["video_prompt"]
    assert "крупно пюре с 2 котлетами" in last["video_prompt_by_lang"]["ru"]


def test_generate_full_production_with_approved_frames_falls_back_on_invalid_prompt_format(monkeypatch):
    def _fake_gemini(_prompt: str, **_kwargs) -> str:
        return "{\"unexpected\": true}"

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    monkeypatch.setattr("app.pipeline.target_languages_from_env", lambda: ["ru"])
    scenes = [
        {
            "scene": 1,
            "model": "veo3_fast",
            "duration_sec": 4,
            "text": "теперь аккуратно мешаем",
            "action": "Бабушка перемешивает тесто лопаткой",
            "continuity_anchors": ["миска", "лопатка"],
        }
    ]
    approved = [{"start_frame_prompt_ru": "Бабушка у миски", "end_frame_prompt_ru": "пусто"}]

    out = asyncio.run(generate_full_production(scenes, approved))

    scene = out["json_plan"][0]
    assert "Бабушка у миски" in scene["start_frame_prompt"]
    assert scene["end_frame_prompt"] == "пусто"
    assert "4-second clip from the approved frame" in scene["video_prompt"]
    assert "CHARACTERS SPEAKS: теперь аккуратно мешаем" in scene["video_prompt"]


def test_generate_full_production_translates_dialogue_by_language(monkeypatch):
    def _fake_gemini(_prompt: str, **_kwargs) -> str:
        return "not a json production payload"

    async def _fake_translate(text: str, target_language: str) -> str:
        return f"{target_language.upper()}::{text}"

    monkeypatch.setattr("app.pipeline.gemini_generate_sync", _fake_gemini)
    monkeypatch.setattr("app.pipeline.target_languages_from_env", lambda: ["ru", "en"])
    monkeypatch.setattr("app.pipeline._translate_scene_text", _fake_translate)
    scenes = [
        {
            "scene": 1,
            "model": "veo3_fast",
            "duration_sec": 6,
            "dialogue_mode": "multi",
            "dialogue": [
                {"speaker": "grandson", "text": "Ух ты, какие крылья"},
                {"speaker": "grandma", "text": "Сейчас попробуем вместе"},
            ],
            "text": "Ух ты, какие крылья [пауза] Сейчас попробуем вместе",
            "action": "Внук тянется к тарелке, бабушка улыбается",
        }
    ]

    out = asyncio.run(generate_full_production(scenes, None))

    scene = out["json_plan"][0]
    assert scene["dialogue_by_lang"]["ru"][0]["text"] == "Ух ты, какие крылья."
    assert scene["dialogue_by_lang"]["en"][0]["text"] == "EN::Ух ты, какие крылья."
    assert scene["speech_by_lang"]["en"] == "EN::Ух ты, какие крылья. [пауза] EN::Сейчас попробуем вместе."
    assert scene["speech_plan_by_lang"]["en"][0]["speaker"] == "grandson"
    assert "CHARACTERS SPEAKS: EN::Ух ты, какие крылья. [пауза] EN::Сейчас попробуем вместе." in scene["video_prompt_by_lang"]["en"]
    assert "speaker_dialogue_order: GRANDSON, GRANDMA" in scene["video_prompt_by_lang"]["ru"]
    assert "GRANDSON: Ух ты, какие крылья." in scene["video_prompt_by_lang"]["ru"]
    assert "GRANDMA: Сейчас попробуем вместе." in scene["video_prompt_by_lang"]["ru"]
    assert "voice_lock_full_grandson:" in scene["video_prompt_by_lang"]["ru"]
    assert "voice_lock_full_grandma:" in scene["video_prompt_by_lang"]["ru"]
    assert "GRANDSON: EN::Ух ты, какие крылья." in scene["video_prompt_by_lang"]["en"]
    assert "all spoken phrases and voiceover are in Russian language only" in scene["video_prompt_by_lang"]["ru"]
    assert "all spoken phrases and voiceover are in English language only" in scene["video_prompt_by_lang"]["en"]
    assert "Russian language" not in scene["video_prompt_by_lang"]["en"]
    assert "spoken Russian speech" not in scene["video_prompt_by_lang"]["en"]
    assert "cartoon cat" in scene["video_prompt_by_lang"]["ru"]
    assert "cartoon cat" in scene["video_prompt_by_lang"]["en"]
    assert "no on-screen text or subtitles" in scene["video_prompt_by_lang"]["ru"].lower()
    assert "no background music" in scene["video_prompt_by_lang"]["en"].lower()


def test_generate_script_composes_full_text_and_scenes(monkeypatch):
    async def _fake_full_text(text: str, dish_name: str | None = None, **_kwargs):
        assert text == "сырники"
        assert dish_name == "сырники"
        return "полный рецепт"

    async def _fake_scenes(concept: str, *, full_recipe_text: str, **_kwargs):
        assert concept == "сырники"
        assert full_recipe_text == "полный рецепт"
        return {"json_plan": [{"scene": 1}]}

    monkeypatch.setattr("app.pipeline.generate_recipe_full_text", _fake_full_text)
    monkeypatch.setattr("app.pipeline.generate_scenes_plan", _fake_scenes)
    out = asyncio.run(generate_script("сырники"))
    assert out["json_plan"][0]["scene"] == 1


def test_viral_brief_series_context_reaches_model_and_changes_cache(monkeypatch):
    prompts = []
    async def fake_text(prompt):
        prompts.append(prompt)
        return json.dumps({'main_hook': 'Мандарины', 'strongest_first_phrase': 'Новогодний десерт', 'strongest_first_frame': 'Десерт крупно'})
    monkeypatch.setattr(pipeline_llm_steps, 'gemini_text', fake_text)
    for title in ('Новогодние рецепты', 'Летние рецепты'):
        asyncio.run(generate_viral_concept_brief('context-cache-test-mandarin', full_recipe_text='Сливки и мандарины', editorial_context={'series': {'title': title}}))
    assert len(prompts) == 2
    assert 'Новогодние рецепты' in prompts[0]
    assert 'Летние рецепты' in prompts[1]


def test_scene_revision_uses_latest_plan_as_authority_over_old_recipe():
    latest = [{"scene": 1, "text": "Рождественская ярмарка дома"}]
    payload = pipeline_llm_steps.build_scenes_plan_payload(
        "трдельники", "Обернуть плёнкой и перенести на металл", "Убрать плёнку", latest,
        viral_concept_brief={"main_hook": "старый хук"},
        analytics_feedback={"audit": "отчёт для брифа"},
    )
    assert payload["revision_context"]["base"] == "previous_scenes"
    assert payload["revision_context"]["recipe_role"] == "reference_only"
    assert payload["revision_context"]["preserve_unrequested_fields"] is True
    assert payload["previous_scenes"] == latest
    assert set(payload) == {"full_recipe_text", "feedback", "previous_scenes", "revision_context"}
    prompt = pipeline_llm_steps.build_scenes_plan_prompt(payload)
    assert "старый хук" not in prompt
    assert "отчёт для брифа" not in prompt
    assert "Viral Concept Brief" not in prompt


@pytest.mark.parametrize("approved_frames", [None, [{"start_frame_prompt_ru": "Готовый кадр"}]])
def test_full_production_uses_recipe_and_approved_scene_without_viral_brief(monkeypatch, approved_frames):
    captured = []

    def fake_model(prompt, **_kwargs):
        captured.append(prompt)
        return json.dumps({"prompts": [{
            "start_frame_prompt_ru": "Бабушка показывает пирог крупно.",
            "end_frame_prompt_ru": "пусто",
            "video_prompt_en": "Grandma shows the baked pie. CHARACTERS SPEAKS: Пирог готов.",
        }]}, ensure_ascii=False)

    monkeypatch.setattr(pipeline, "gemini_generate_sync", fake_model)
    asyncio.run(generate_full_production(
        [{"scene": 1, "text": "Пирог готов", "action": "Бабушка показывает пирог", "model": "veo3_fast", "duration_sec": 8}],
        approved_frames,
        full_recipe_text="Яблоки нарезать дольками, выложить в форму и испечь с тестом.",
        target_languages=["ru"],
    ))

    prompt = captured[0]
    assert "Яблоки нарезать дольками" in prompt
    assert "Бабушка показывает пирог" in prompt
    assert "viral_concept_brief" not in prompt
    assert "Viral Concept Brief" not in prompt


@pytest.mark.parametrize("approved_frames", [None, [{"start_frame_prompt_ru": "Устаревший черновик кадра"}]])
def test_production_revision_uses_latest_result(monkeypatch, approved_frames):
    captured = []

    def fake_model(prompt, **_kwargs):
        captured.append(prompt)
        return json.dumps({"prompts": [{
            "start_frame_prompt_ru": "Последняя утверждённая композиция",
            "end_frame_prompt_ru": "пусто",
            "video_prompt_en": "Grandma lifts the pie with a spatula. CHARACTERS SPEAKS: Пирог готов.",
        }]}, ensure_ascii=False)

    monkeypatch.setattr(pipeline, "gemini_generate_sync", fake_model)
    scene = {"scene": 1, "text": "Пирог готов", "model": "veo3_fast", "duration_sec": 8}
    asyncio.run(generate_full_production(
        [{**scene, "start_frame_prompt": "Устаревшая композиция", "visual_description": "Удалённое описание"}],
        approved_frames,
        full_recipe_text="Яблоки нарезать дольками.",
        user_feedback="Поднять пирог лопаткой.",
        previous_enriched_scenes=[{**scene, "start_frame_prompt": "Последняя утверждённая композиция"}],
        target_languages=["ru"],
    ))

    assert "Последняя утверждённая композиция" in captured[0]
    assert "Поднять пирог лопаткой." in captured[0]
    assert "Устаревшая композиция" not in captured[0]
    assert "Удалённое описание" not in captured[0]
    assert "Устаревший черновик кадра" not in captured[0]


def test_explicit_scene_only_revision_preserves_other_scenes_after_postprocessing(monkeypatch):
    from copy import deepcopy
    previous = [{"scene": n, "text": f"Утверждённая фраза {n}",
                 "action": f"Утверждённое действие {n}", "model": "veo3_fast",
                 "prompt_meta_json": {"custom": [n]}} for n in range(1, 7)]
    original = deepcopy(previous)
    generated = [{"scene": n, "text": f"Самовольная фраза {n}",
                  "action": "Бабушка ставит пергамент в аэрогриль", "model": "veo3_fast"}
                 for n in range(1, 7)]
    async def fake_model(prompt, **_kwargs):
        return json.dumps(generated, ensure_ascii=False)
    monkeypatch.setattr(pipeline_llm_steps, "gemini_text", fake_model)
    result = asyncio.run(pipeline.generate_scenes_plan(
        "Трдельники", full_recipe_text="400 г теста, яйцо, сахар, корица",
        previous_scenes=previous,
        user_feedback="1. Исправить первую фразу\n2. Всё ок только в сцене 3 поставить с пергаментом",
        latest_feedback="Всё ок только в сцене 3 поставить с пергаментом",
    ))
    assert len(result["json_plan"]) == 6
    for index in (0, 1, 3, 4, 5):
        assert result["json_plan"][index] == original[index]
    assert "пергамент" in result["json_plan"][2]["action"]
    assert previous == original


@pytest.mark.parametrize("numbers", [[1,2,3,4], [1,2,3,3,5,6]])
def test_scene_only_revision_rejects_renumbering_instead_of_replacing_plan(monkeypatch, numbers):
    async def fake_model(prompt, **_kwargs):
        return json.dumps([{"scene": n, "text": "новый", "action": "ставит"} for n in numbers])
    monkeypatch.setattr(pipeline_llm_steps, "gemini_text", fake_model)
    with pytest.raises(ValueError, match="структуру"):
        asyncio.run(pipeline.generate_scenes_plan(
            "Трдельники", full_recipe_text="тесто",
            previous_scenes=[{"scene": n, "text": str(n)} for n in range(1,7)],
            user_feedback="Все ок только в сцене 3 бабушка ставит с пергаментом",
        ))


@pytest.mark.parametrize('feedback, expected', [
    ('Все ок только в сцене 3 поставить с пергаментом', 3),
    ('Исправь: Только в сцене 2 поменять действие', 2),
    ('Все ок, только в сцене 3, бабушка ставит с пергаментом', 3),
    ('Только в сцене 3 и 4 поменять действие', None),
    ('Только в сцене 3, 4 поменять действие', None),
    ('Только в сцене 3 поменять действие и первую фразу', None),
    ('Можно 5 или 6 сцен убрать дважды легко в первом кадре и правку в 3ей сцене', None),
    ('Убери упоминание о плёнке вообще', None),
])
def test_scene_revision_scope_is_conservative(feedback, expected):
    from app.scene_plan_revision import exclusive_scene_number
    assert exclusive_scene_number(feedback) == expected
