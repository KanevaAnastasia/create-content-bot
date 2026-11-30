from app.dish_visuals import build_dish_visual_brief


def test_dish_visual_brief_rejects_invented_ingredients_generically():
    brief = build_dish_visual_brief(
        "Бешбармак",
        "Отварить мясо, нарезать лук полукольцами, сварить пласты теста.",
    )

    assert "Отварить мясо" in brief
    assert "Do not invent extra toppings" in brief
    assert "boiled eggs" not in brief.lower()


def test_image_dish_brief_keeps_visual_rules_without_title_or_script():
    brief = build_dish_visual_brief(
        "Как сохранить свежесть зелени",
        "Ма, почему зелень в холодильнике вянет?\nСейчас покажу, как её хранить.",
        for_image_prompt=True,
    )

    assert "Как сохранить свежесть зелени" not in brief
    assert "Ма, почему" not in brief
    assert "Сейчас покажу" not in brief
    assert "Do not invent extra toppings" in brief


def test_dish_visual_brief_requires_canonical_appearance_and_readable_framing():
    brief = build_dish_visual_brief("Баурсаки", "Нарезать тесто ромбами и обжарить во фритюре.")

    assert "canonical real-world appearance" in brief
    assert "The main food must be framed" in brief
    assert "small puffy pieces of deep-fried dough" in brief


def test_dish_visual_brief_has_chak_chak_canonical_structure():
    brief = build_dish_visual_brief(
        "Чак-чак", "Обжарить кусочки теста и смешать с медовым сиропом.", for_image_prompt=True,
    )

    assert "many small, irregular solid pieces" in brief
    assert "glossy honey syrup into a mound" in brief
    assert "piece shape, ingredient structure, surface texture, or serving form" in brief
