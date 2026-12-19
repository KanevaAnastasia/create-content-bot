import json

import pytest

from app import advertising_generation
from app.handlers.handlers_media_scene import _append_scene_identity_to_image_prompt
from app.handlers.handlers_state_media import (
    _ensure_advertising_product_video_lock,
    _fallback_social_copy,
    _social_copy_prompt,
)


PRODUCT = {
    "product_name": "Пена для обуви CleanStep",
    "short_product_lock": "белый флакон с синей крышкой и круглой синей этикеткой",
}


def _native(scenes):
    return [dict(s, advertising_product_required=i == 1) for i, s in enumerate(scenes)]


def test_advertising_campaigns_returns_five_selectable_variants(monkeypatch):
    monkeypatch.setattr(
        advertising_generation,
        "gemini_generate_sync",
        lambda *_args, **_kwargs: json.dumps(
            {
                "campaigns": [
                    {
                        "title": f"Идея {index}",
                        "hook": f"Хук {index}",
                        "idea": f"Отдельный сюжет {index}",
                        "product_role": "Товар крупно в центре",
                        "cta": "Попробуйте сами",
                    }
                    for index in range(1, 6)
                ]
            },
            ensure_ascii=False,
        ),
    )

    result = advertising_generation.generate_advertising_campaigns(
        source_text="Как почистить белые кроссовки",
        product_brief=PRODUCT,
    )

    assert len(result["campaigns"]) == 5
    assert [item["number"] for item in result["campaigns"]] == [1, 2, 3, 4, 5]
    assert "5 ВАРИАНТОВ РЕКЛАМНОЙ КАМПАНИИ" in result["text"]
    assert "5. Идея 5" in result["text"]


def test_advertising_post_package_has_one_native_product_image_and_clean_copy(monkeypatch):
    monkeypatch.setattr(
        advertising_generation,
        "gemini_generate_sync",
        lambda *_args, **_kwargs: json.dumps(
            {
                "post_text": "Бабушка знает простой секрет. Попробуйте и вы!\n\n#реклама #товар",
                "image_prompts": ["Хук", "Демонстрация", "Результат"],
            },
            ensure_ascii=False,
        ),
    )

    result = advertising_generation.generate_advertising_post_package(
        source_text="Как почистить белые кроссовки",
        product_brief=PRODUCT,
        campaign={"title": "Чистая победа", "idea": "Кот испачкал кроссовки"},
    )

    assert len(result["image_prompts"]) == 1
    assert all("в естественном масштабе" in prompt and "35–50%" not in prompt for prompt in result["image_prompts"])
    assert all("ОБЯЗАТЕЛЬНЫЙ ТОВАР В КАДРЕ" in prompt for prompt in result["image_prompts"])
    assert all("бабушка и рыжий кот" in prompt.lower() for prompt in result["image_prompts"])
    assert "#" not in result["post_text"]
    assert "реклама" not in result["post_text"].lower()


def test_advertising_post_text_feedback_is_applied_and_hashtags_are_removed(monkeypatch):
    captured: list[str] = []

    def fake_generate(prompt, **_kwargs):
        captured.append(prompt)
        return "Короткий новый текст\n\n#реклама #товар"

    monkeypatch.setattr(advertising_generation, "gemini_generate_sync", fake_generate)

    result = advertising_generation.regenerate_advertising_post_text(
        source_text="Как почистить белые кроссовки",
        product_brief=PRODUCT,
        campaign={"title": "Чистая победа"},
        current_text="Старый длинный текст",
        feedback="Сделай в два раза короче",
    )

    assert result == "Короткий новый текст"
    assert "Сделай в два раза короче" in captured[0]
    assert "Фидбэк пользователя обязателен" in captured[0]


def test_advertising_post_image_feedback_cannot_remove_product_lock():
    result = advertising_generation.ensure_advertising_post_image_prompt(
        "Новый светлый фон",
        product_brief=PRODUCT,
    )

    assert "Новый светлый фон" in result
    assert "в естественном масштабе" in result and "35–50%" not in result
    assert "ОБЯЗАТЕЛЬНЫЙ ТОВАР В КАДРЕ" in result
    assert "Вертикаль 4:5" in result


@pytest.mark.parametrize("source_count, expected_count", [(3, 3), (4, 4), (5, 5), (6, 6)])
def test_advertising_scene_plan_for_how_to_has_veo_scenes_and_one_integration(monkeypatch, source_count, expected_count):
    monkeypatch.setattr(
        advertising_generation,
        "gemini_generate_sync",
        lambda prompt, **_kwargs: json.dumps(
            {"speech_edits": []} if "РЕДАКТУРА РЕКЛАМНОГО РОЛИКА" in prompt else {
                "title": "Белые кроссовки снова чистые",
                "content_type": "how_to",
                "scenes": [
                    {
                        "speech_ru": f"Шаг {index}",
                        "action": f"Бабушка очищает кроссовки, этап {index}",
                        "advertising_product_required": index == 2,
                        "visual_description": "Флакон стоит рядом с белыми кроссовками" if index == 2 else "Белые кроссовки",
                        "shot_type": "close-up",
                        "characters": ["grandma", "cat"],
                        "product_use": "Флакон целиком виден справа от кроссовок",
                    }
                    for index in range(1, source_count + 1)
                ],
            },
            ensure_ascii=False,
        ),
    )

    result = advertising_generation.generate_advertising_scene_plan(
        source_text="Как почистить белые кроссовки",
        product_brief=PRODUCT,
    )

    scenes = result["json_plan"]
    assert result["content_type"] == "how_to"
    assert len(scenes) == expected_count
    assert scenes[-1]["retention_function"] == "payoff"
    assert all(scene["model"] == "veo3_fast" for scene in scenes)
    assert all(scene["duration_sec"] == 8 for scene in scenes)
    assert result["text_plan"].count("Товар:") == 1
    for i, scene in enumerate(scenes):
        assert scene["advertising_product_required"] == (i == 1)
        assert ("ОБЯЗАТЕЛЬНЫЙ ТОВАР В КАДРЕ" in scene["action"]) == (i == 1)
        assert bool(scene["product_use"]) == (i == 1)


def test_advertising_production_keeps_product_description_only_in_start_prompt(monkeypatch):
    monkeypatch.setattr(
        advertising_generation,
        "gemini_generate_sync",
        lambda *_args, **_kwargs: json.dumps(
            {
                "prompts": [
                    {
                        "start_frame_prompt_ru": "Бабушка держит флакон рядом с кроссовками.",
                        "speech_by_lang": {"ru": "Покажу первый шаг.", "en": "Here is the first step."},
                        "video_prompt_by_lang": {"ru": "8-second Veo shot.", "en": "8-second Veo shot."},
                    }
                ]
            },
            ensure_ascii=False,
        ),
    )
    result = advertising_generation.generate_advertising_production(
        [
            {
                "scene": 1,
                "text": "Покажу первый шаг.",
                "action": "Бабушка показывает товар.",
                "display_action": "Бабушка показывает товар.",
                "characters": ["grandma", "cat"],
            }
        ],
        product_brief=PRODUCT,
        target_languages=["ru", "en"],
    )
    scene = result["json_plan"][0]
    assert "ОБЯЗАТЕЛЬНЫЙ ТОВАР В КАДРЕ" in scene["start_frame_prompt"]
    assert all("approved start frame" in prompt for prompt in scene["video_prompt_by_lang"].values())
    assert all("MANDATORY PRODUCT CONTINUITY" not in prompt for prompt in scene["video_prompt_by_lang"].values())
    assert all(PRODUCT["short_product_lock"] not in prompt for prompt in scene["video_prompt_by_lang"].values())
    assert scene["video_prompt_by_lang"].keys() == {"ru"}
    assert scene["speech_by_lang"].keys() == {"ru"}
    assert scene["video_approvals_by_lang"] == {"ru": False}


def test_advertising_keeps_planned_move_and_shared_light_in_production(monkeypatch):
    from app.camera_moves import CAMERA_MOVES

    requests = []
    light = "Мягкий свет из окна слева, тёплые тени."
    foreground = "Край косяка слева, пятно на дверце заметно в центре."
    cue = "Когда бабушка протягивает руку к пятну, остановка на её руке."

    def generate(prompt, **kwargs):
        requests.append(prompt)
        if "РЕДАКТУРА РЕКЛАМНОГО РОЛИКА" in prompt:
            return '{"speech_edits":[]}'
        if len(requests) > 1:
            return '{"prompts": []}'
        return json.dumps({"scenes": [
            {"advertising_product_required": False, "speech_ru": "Как убрать это пятно?",
             "action": "Бабушка протягивает руку к пятну.", "location": "Кухня", "lighting": light,
             "camera_design": {"planned_move": "slider_right", "framing": foreground, "camera_motion": cue}},
            {"advertising_product_required": True, "speech_ru": "Мне помогает пена.",
             "action": "Бабушка отвинчивает крышку.", "location": "Кухня", "lighting": "Холодная лампа справа.",
             "camera_design": {"planned_move": "static", "static_reason": "Нужен точный вид резьбы."}},
            {"advertising_product_required": False, "speech_ru": "Пятна больше нет.",
             "action": "Бабушка показывает дверцу.", "location": "Кухня"},
        ]}, ensure_ascii=False)

    monkeypatch.setattr(advertising_generation, "gemini_generate_sync", generate)
    plan = advertising_generation.generate_advertising_scene_plan(source_text="Флакон", product_brief=PRODUCT)
    assert CAMERA_MOVES["slider_right"].label in plan["text_plan"]
    production = advertising_generation.generate_advertising_production(plan["json_plan"], product_brief=PRODUCT)
    opening, detail, _ = production["json_plan"]
    assert opening["camera_design"]["planned_move"] == "slider_right"
    assert detail["camera_design"]["planned_move"] == "static"
    assert foreground in opening["start_frame_prompt"]
    assert cue in opening["video_prompt"]
    assert CAMERA_MOVES["slider_right"].command in opening["video_prompt"]
    assert "with a locked camera" not in requests[-1]
    assert "reframing" not in detail["video_prompt"]
    assert not opening["end_frame_requested"]
    assert all(light in scene["start_frame_prompt"] for scene in (opening, detail))
    assert "white balance" in opening["video_prompt"]


def test_new_advertising_plan_adds_default_motion_only_where_camera_is_unspecified(monkeypatch):
    monkeypatch.setattr(advertising_generation, "gemini_generate_sync", lambda *args, **kwargs: json.dumps({
        "speech_edits": [],
        "scenes": [
            {"action": "Бабушка открывает ящик.", "advertising_product_required": False, "speech_ru": "Как хранить щётки?",
             "camera_design": {"planned_move": "static", "static_reason": "Сопоставление с финальным кадром."}},
            {"action": "Бабушка ставит флакон рядом.", "advertising_product_required": True, "speech_ru": "А сюда я ставлю флакон.",
             "camera_design": {"planned_move": "static", "camera_motion": "Камера держится неподвижно."}},
            {"action": "Бабушка показывает результат.", "advertising_product_required": False, "speech_ru": "Теперь всё под рукой."},
        ],
    }))
    scenes = advertising_generation.generate_advertising_scene_plan(
        source_text="Флакон", product_brief=PRODUCT,
    )["json_plan"]
    assert scenes[0]["camera_design"]["planned_move"] == "static"
    assert scenes[1]["camera_design"]["planned_move"] == "static"
    assert scenes[2]["camera_design"]["planned_move"] == "slow_zoom_in"


def test_new_advertising_plan_reviews_the_whole_spoken_script_before_approval(monkeypatch):
    scenes = [
        {"action": "Бабушка ставит ведро у грязной полосы.", "speech_ru": "Сейчас буду мыть пол."},
        {"action": "Швабра проходит по грязной полосе.", "speech_ru": "Я держу рукоятку и веду швабру."},
        {"action": "Бабушка показывает чистый пол.", "speech_ru": "Чистый пол и качественные материалы."},
    ]
    improved = "Тимоша, посиди на стуле. Проверим, уйдёт ли эта грязь за один проход."
    calls = []

    def generate(prompt, **kwargs):
        calls.append(prompt)
        if len(calls) == 1:
            return json.dumps({"scenes": _native(scenes)}, ensure_ascii=False)
        return json.dumps({"speech_edits": [
            {"scene": 2, "issue": "Реплика диктует действие вместо вопроса к результату.", "speech_ru": improved},
        ]}, ensure_ascii=False)

    monkeypatch.setattr(advertising_generation, "gemini_generate_sync", generate)
    plan = advertising_generation.generate_advertising_scene_plan(
        source_text="Швабра и ведро.", product_brief=PRODUCT,
    )
    assert len(calls) == 2
    for scene in scenes:
        assert scene["action"] in calls[1] and scene["speech_ru"] in calls[1]
    assert plan["json_plan"][1]["text"] == improved
    assert plan["json_plan"][1]["display_action"] == scenes[1]["action"]
    assert plan["json_plan"][2]["text"] == scenes[2]["speech_ru"]
    assert improved in plan["text_plan"]


def test_advertising_speech_review_retries_without_dropping_the_required_ending(monkeypatch):
    ending = "Подписывайтесь на бабушку, тут много вкусных и простых рецептов и секретов."
    scenes = [
        {"action": "Бабушка показывает ведро.", "speech_ru": "Сейчас покажу швабру."},
        {"action": "Она отжимает тряпку.", "speech_ru": "С тряпкой руками возиться не надо."},
        {"action": "Бабушка показывает сухие руки.", "speech_ru": ending},
    ]
    improved = "Руки сухие. " + ending
    requested = []

    def generate(prompt, **kwargs):
        requested.append(prompt)
        if len(requested) == 1:
            return json.dumps({"scenes": _native(scenes)})
        return json.dumps({"speech_edits": [
            {"scene": 3, "issue": "Нужна связь с результатом.", "speech_ru": "Руки сухие." if len(requested) == 2 else improved},
        ]})

    monkeypatch.setattr(advertising_generation, "gemini_generate_sync", generate)
    plan = advertising_generation.generate_advertising_scene_plan(
        source_text=f"Финал дословно «{ending}»", product_brief=PRODUCT,
    )
    assert "Сохрани точную фразу из задания." in requested[2]
    assert plan["json_plan"][-1]["text"] == improved


def test_advertising_speech_review_rejects_a_broken_review_instead_of_showing_the_draft(monkeypatch):
    scenes = [{"action": "Бабушка показывает ведро.", "speech_ru": "Сейчас покажу швабру."}] * 3
    replies = iter([
        json.dumps({"scenes": _native(scenes)}),
        '{"speech_edits": [{"scene": 4, "issue": "Повтор.", "speech_ru": "Готово."}]}',
        '{"speech_edits": [{"scene": 2, "issue": "Повтор.", "speech_ru": ""}]}',
    ])
    monkeypatch.setattr(advertising_generation, "gemini_generate_sync", lambda *args, **kwargs: next(replies))
    with pytest.raises(ValueError, match="Редактура сценария не прошла проверку"):
        advertising_generation.generate_advertising_scene_plan(
            source_text="Швабра и ведро.", product_brief=PRODUCT,
        )


def test_advertising_product_reference_survives_as_file_backed_session_value(tmp_path):
    path = tmp_path / "product.jpg"
    path.write_bytes(b"product-reference")
    session = {advertising_generation.ADVERTISING_PRODUCT_PATH_SESSION_KEY: str(path)}
    assert advertising_generation.advertising_product_reference_bytes(session) == [b"product-reference"]


def test_advertising_lock_is_reapplied_to_image_prompt_after_edits():
    lock = advertising_generation.advertising_product_lock_ru(PRODUCT)
    prompt = _append_scene_identity_to_image_prompt(
        "Бабушка начинает чистить белые кроссовки.",
        {
            "generation_mode": "advertising",
            "model": "veo3_fast",
            "characters": ["grandma", "cat"],
            "advertising_product_lock_ru": lock,
        },
    )
    assert lock in prompt
    assert "не создавать вторую упаковку" in prompt


def test_advertising_video_prompt_replaces_legacy_product_description_with_start_frame_reference():
    product_lock = advertising_generation.advertising_product_lock_en(PRODUCT)
    prompt = _ensure_advertising_product_video_lock(
        {
            "generation_mode": "advertising",
            "advertising_product_lock_en": product_lock,
        },
        f"Slow camera move. {product_lock}",
    )
    assert "approved start frame" in prompt
    assert "MANDATORY PRODUCT CONTINUITY" not in prompt
    assert PRODUCT["product_name"] not in prompt


def test_advertising_social_copy_is_not_forced_into_recipe_language():
    prompt = _social_copy_prompt(
        "Как почистить белые кроссовки",
        advertising=True,
        product_context="Пена CleanStep",
    )
    assert "Не превращай бытовую инструкцию или историю в рецепт" in prompt
    assert "Пена CleanStep" in prompt
    fallback = _fallback_social_copy("Как почистить белые кроссовки", advertising=True)
    assert "#реклама" in fallback["instagram_ru"]
    assert "#ad" in fallback["instagram_en"]


def test_advertising_editorial_rules_bind_comment_first_person_and_canonical_names(monkeypatch):
    captured = []
    def generate(prompt, **kwargs):
        captured.append(prompt)
        return json.dumps({'campaigns': [{'title': 'Оливье', 'idea': 'Я нарезаю оливье'}] * 5})
    monkeypatch.setattr(advertising_generation, 'gemini_generate_sync', generate)
    comment = 'Сначала оливье с нарезкой, затем смузи, тесто и крем; отличный подарок.'
    advertising_generation.generate_advertising_campaigns(source_text='Pioneer', product_brief={'owner_comment': comment})
    assert comment in captured[0]
    assert 'основа КАЖДОГО концепта' in captured[0]
    assert 'от её первого лица' in captured[0]
    assert 'Тимоша' in captured[0]
    assert 'Мурзик' not in captured[0]


def test_advice_ad_preserves_two_speakers_through_production(monkeypatch):
    dialogue = [{'speaker': 'daughter', 'text': 'Мам, почему мои полотенца после стирки жёсткие?'},
                {'speaker': 'grandma', 'text': 'Сейчас покажу, что я делаю, чтобы они оставались мягкими.'}]
    scenes = [{'speech_ru': 'stale monologue', 'action': 'Дочь рядом с бабушкой',
               'dialogue': dialogue, 'characters': ['daughter', 'grandma', 'cat']}] + [
                   {'speech_ru': 'Показываю приём', 'action': 'Бабушка показывает товар'}] * 2
    prompts = []
    def generate(prompt, **kwargs):
        prompts.append(prompt)
        if "РЕДАКТУРА РЕКЛАМНОГО РОЛИКА" in prompt:
            return '{"speech_edits": []}'
        return json.dumps({'scenes': _native(scenes)} if len(prompts) == 1 else {'prompts': [
            {'speech_by_lang': {'ru': 'Wrong monologue'}, 'video_prompt_by_lang': {'ru': 'Wrong monologue'}}] * 3})
    monkeypatch.setattr(advertising_generation, 'gemini_generate_sync', generate)
    brief = dict(PRODUCT, video_style='advice')
    plan = advertising_generation.generate_advertising_scene_plan(source_text='Полотенца', product_brief=brief)
    assert plan['video_style'] == 'advice'
    assert 'Дочь:' in plan['text_plan']
    result = advertising_generation.generate_advertising_production(scenes_plan=plan['json_plan'], product_brief=brief)
    first = result['json_plan'][0]
    assert first['dialogue'] == dialogue
    assert first['speech_plan_by_lang']['ru'][0]['speaker'] == 'daughter'
    assert first['speech_by_lang']['ru'] == ' '.join(x['text'] for x in dialogue)
    assert 'Wrong monologue' not in first['video_prompt']
    assert dialogue[0]['text'] in first['video_prompt']
    assert 'ВЫБРАНА ПОДАЧА СОВЕТ' in prompts[0]


def test_advice_ad_rejects_narration_instead_of_dialogue(monkeypatch):
    monkeypatch.setattr(advertising_generation, 'gemini_generate_sync', lambda *a, **k: json.dumps({'scenes': _native([{'speech_ru': 'Моя дочка спросила'}] * 3)}))
    with pytest.raises(ValueError, match='вопрос дочери'):
        advertising_generation.generate_advertising_scene_plan(source_text='Полотенца', product_brief=dict(PRODUCT, video_style='advice'))


@pytest.mark.parametrize("flags", [[True, True, True], [False, True, True], [False] * 3, [False, "false", True], [False, True], [False] + [True] * 6])
def test_advertising_retries_invalid_native_placement_once(monkeypatch, flags):
    calls = []

    def generate(prompt, **kwargs):
        calls.append(prompt)
        return json.dumps({"scenes": [{"advertising_product_required": flag} for flag in flags]})

    monkeypatch.setattr(advertising_generation, "gemini_generate_sync", generate)
    with pytest.raises(ValueError, match="показом товара"):
        advertising_generation.generate_advertising_scene_plan(source_text="Уход за обувью", product_brief=PRODUCT)
    assert len(calls) == 2
    assert "НАТИВНАЯ РЕКЛАМА" in calls[0]
    assert "Исправь размещение" in calls[1]


def test_advertising_placement_survives_production_and_reference_loading(tmp_path, monkeypatch):
    photo = tmp_path / "ad.jpg"
    photo.write_bytes(b"shoe-product")
    session = {"advertising_product_path": str(photo)}
    draft = {"scenes": _native([
        {"action": "Бабушка показывает подошву", "speech_ru": "Как отмыть обувь?"},
        {"action": "Бабушка берёт пену", "speech_ru": "Здесь я беру пену."},
        {"action": "Бабушка промокает шнурки", "speech_ru": "Шнурки выстираю отдельно."},
    ])}
    plan = advertising_generation.build_advertising_scene_plan(draft, product_brief=PRODUCT)
    monkeypatch.setattr(advertising_generation, "gemini_generate_sync", lambda *a, **k: '{"prompts":[]}')
    result = advertising_generation.generate_advertising_production(plan["json_plan"], product_brief=PRODUCT)
    for i, scene in enumerate(result["json_plan"]):
        show = i == 1
        assert scene["advertising_product_required"] is show
        assert scene["prompt_meta_json"]["advertising_product_required"] is show
        assert (PRODUCT["short_product_lock"] in scene["start_frame_prompt"]) is show
        assert ("Use the product exactly" in scene["video_prompt"]) is show
        restored = {"generation_mode": "advertising", "prompt_meta_json": scene["prompt_meta_json"]}
        assert ("Use the product exactly" in _ensure_advertising_product_video_lock(restored, "Move")) is show
        assert advertising_generation.advertising_product_reference_bytes(session, restored) == (
            [b"shoe-product"] if show else []
        )
