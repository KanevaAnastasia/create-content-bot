"""Exercise the actual creative entry points without a provider or a live database."""
import json

import pytest

from app import advertising_generation as ads
from app import cache, discipline_intro, discipline_modes, llm_utils, pipeline, story_generation
from app import pipeline_llm_steps as steps
from app.advice_generation import advice_concept_input
from app.formatting import format_viral_concept_brief
from app.handlers import inner_boss_workflow
from app.text_settings import LEGACY_GUEST_TEXT
from app.viral_retention import normalize_viral_concept_brief


def assert_hook_choice(prompt):
    assert prompt.count("Семь смертных грехов") == 1
    for motive in ("гордыня", "алчность", "зависть", "гнев", "похоть", "чревоугодие", "уныние"):
        assert motive in prompt.lower()
    assert "три разных" in prompt
    assert "дословно" in prompt


def test_recipe_and_advice_hooks_continue_from_concepts_through_plan():
    question = "Мам, почему у меня курица сухая?"
    for idea in ("Куриная грудка", advice_concept_input("Куриная грудка", "advice")):
        prompt = steps.build_concepts_prompt(idea, "", [])
        assert_hook_choice(prompt)
        assert "в hook" in prompt and idea in prompt
    brief = steps.build_viral_concept_brief_prompt(concept=question, full_recipe_text="Куриная грудка")
    assert_hook_choice(brief)
    assert "alternative_hooks" in brief and "разные мотивы" in brief
    plan = steps.build_scenes_plan_prompt({"viral_concept_brief": {"strongest_first_phrase": question}})
    assert_hook_choice(plan)
    assert question in plan and "strongest_first_phrase" in plan
    revision = {"previous_scenes": [{"scene": 1, "text": question}], "editable_scene_number": 3}
    assert "Семь смертных грехов" not in steps.build_scenes_plan_prompt(revision)
    assert_hook_choice(steps.build_scenes_plan_prompt({**revision, "editable_scene_number": 1}))


def test_visual_only_and_long_planning_keep_their_contracts():
    args = dict(concept="Чипсы", full_recipe_text="Запечь", user_feedback="", generation_comment="")
    silent = pipeline._build_silence_scenes_plan_prompt(**args)
    long = pipeline._build_long_scenes_plan_prompt(**args)
    assert "Семь смертных грехов" in silent and "только зрительно" in silent
    assert "Do not write speech" in silent
    assert_hook_choice(long)
    assert "finished ready dish presentation" in long


def test_brief_keeps_ranked_alternatives_and_skips_duplicate_winner():
    data = {"strongest_first_phrase": "Сколько стоят мясные чипсы?",
            "alternative_hooks": ["Сколько стоят мясные чипсы!", "Какой хруст!", "какой хруст?"],
            "hooks": {"emotional": ["Какой хруст!", "Опять крошки?", "Снова крошки!"],
                      "useful": ["Хватит одной грудки?"]}}
    brief = normalize_viral_concept_brief(data, concept="Чипсы")
    # After the first emotional line, sample a different group before returning to it.
    assert brief["alternative_hooks"] == ["Какой хруст!", "Хватит одной грудки?", "Опять крошки?"]
    card = format_viral_concept_brief(brief)
    assert card.count("Какой хруст!") == 1
    assert card.index("Хватит одной грудки?") < card.index("Опять крошки?")
    assert not normalize_viral_concept_brief({}, concept="Чипсы")["alternative_hooks"]


def test_best_alternatives_survive_without_groups_or_malformed_entries():
    data = {"main_hook": "Почему чипсы дорогие?", "alternative_hooks": [
        {"text": "скрытые данные"}, "С чем подать?", "Сколько порций?", "Сложно ли?", "Другой заход",
    ]}
    brief = normalize_viral_concept_brief(data, concept="Чипсы")
    assert brief["alternative_hooks"] == ["С чем подать?", "Сколько порций?", "Сложно ли?"]
    assert "С чем подать?" in format_viral_concept_brief(brief)


@pytest.mark.parametrize("mode", [None, *discipline_modes.LABELS])
def test_story_hook_reaches_each_generated_format_without_extra_calls(monkeypatch, mode):
    calls = []
    def writer(prompt, **kwargs):
        calls.append(prompt)
        return json.dumps({"title": "План", "voiceover_text": "План готов.\n\nШаг один. Открой книгу."})
    monkeypatch.setattr(story_generation, "gemini_generate_sync", writer)
    story_generation.generate_story_voiceover("Читать по вечерам", discipline_mode=mode)
    prompt, = calls
    assert_hook_choice(prompt)
    assert discipline_modes.script_direction(mode) in prompt


def test_intro_boss_and_requested_rewrite(monkeypatch):
    calls = []
    def writer(prompt, **kwargs):
        calls.append(prompt)
        return json.dumps({"script": "Сцена 1", "vasily": "Опять отвлёкся.", "anastasia": "Убери телефон.",
                           "title": "Книга", "voiceover_text": "Книга лежит под телефоном.", "missing_changes": []})
    for module in (llm_utils, discipline_intro, story_generation):
        monkeypatch.setattr(module, "gemini_generate_sync", writer)
    inner_boss_workflow.draft_script("Хочу читать")
    discipline_intro.generate_discipline_intro_dialogue("Чтение")
    story_generation.generate_story_voiceover("Чтение", previous_text="Читаю.", user_feedback="Смени хук")
    boss, intro, revision, review = calls
    for prompt in (boss, intro, revision):
        assert_hook_choice(prompt)
    assert "только если" in revision.lower()
    assert "missing_changes" in review


def test_ad_campaign_script_review_and_posts_keep_one_promise(monkeypatch):
    calls = []
    def writer(prompt, **kwargs):
        calls.append(prompt)
        return json.dumps({"campaigns": [{"hook": f"Где ключ {i}?"} for i in range(5)],
                           "scenes": [{"speech_ru": "Ищу ключ.", "action": "Открывает ящик.",
                                       "advertising_product_required": i == 1} for i in range(3)],
                           "speech_edits": [], "post_text": "Где ключ?"})
    monkeypatch.setattr(ads, "gemini_generate_sync", writer)
    args = dict(source_text="Ключница", product_brief={"product_name": "Ключница"})
    campaign = ads.generate_advertising_campaigns(**args)["campaigns"][0]
    ads.generate_advertising_scene_plan(**args, selected_campaign=campaign)
    ads.generate_advertising_post_package(**args, campaign=campaign)
    ads.regenerate_advertising_post_text(**args, campaign=campaign, current_text="Где ключ?")
    concepts, plan, review, post, revision = calls
    assert "разные мотивы" in concepts
    for prompt in calls:
        assert_hook_choice(prompt)
        assert "скидк" in prompt and "отзывы" in prompt
    for prompt in (plan, review, post, revision):
        assert campaign["hook"] in prompt
    assert "speech_edits" in review


def test_no_new_hook_in_guest_or_translation(monkeypatch):
    monkeypatch.setattr(cache, "_concepts", {})
    cache.set_concepts("Курица", "", [], {"concepts": ["Для автора"]})
    token = LEGACY_GUEST_TEXT.set(True)
    try:
        assert "Семь смертных грехов" not in steps.build_concepts_prompt("Курица", "", [])
        assert cache.get_concepts("Курица", "", []) is None
    finally:
        LEGACY_GUEST_TEXT.reset(token)
    assert cache.get_concepts("Курица", "", []) == {"concepts": ["Для автора"]}
    prompts = []
    def translate(prompt, **kwargs):
        prompts.append(prompt)
        return '{"title":"Plan","voiceover_text":"Open the book."}'
    monkeypatch.setattr(story_generation, "gemini_generate_sync", translate)
    story_generation.generate_story_english_voiceover("План", "Открой книгу.", target_duration_sec=10)
    assert "Семь смертных грехов" not in prompts[0]


def test_storyboard_uses_visual_motive_without_rewriting_book_intro(monkeypatch):
    prompts = []
    def generate(prompt, **kwargs):
        prompts.append(prompt)
        return '{"scenes":[]}'
    monkeypatch.setattr(story_generation, "gemini_generate_sync", generate)
    intro = "Все ключевые идеи книги за одну минуту."
    text = intro + "\n\nПравило двух минут. Откройте книгу."
    result = story_generation.generate_story_scene_plan(
        source_story="Книга.", voiceover_text=text, duration_sec=12, alignment={},
        project_slug="discipline", discipline_mode=discipline_modes.BOOK_IDEAS,
        project_characters=[{"id": "vasily", "display_name": "Василий", "description": "герой"}],
    )
    assert "только зрительно" in prompts[0]
    assert intro.rstrip(".") == result["json_plan"][0]["narration_excerpt"].rstrip(".")


def test_boss_applies_opening_direction_only_to_first_scene(monkeypatch):
    calls = []
    def writer(prompt, **kwargs):
        calls.append(prompt)
        return '{"scene":"Исправленная сцена"}'
    monkeypatch.setattr(llm_utils, "gemini_generate_sync", writer)
    for number in (1, 2):
        scene = {"title": f"Сцена {number}. Чтение · 7 секунд", "body": "Вася листает книгу."}
        inner_boss_workflow.revise_scene(scene, "Добавь неожиданную реакцию")
    assert_hook_choice(calls[0])
    assert "Семь смертных грехов" not in calls[1]
