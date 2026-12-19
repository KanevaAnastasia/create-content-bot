"""Video presentation within advertising; independent of clip/post output."""
ADVICE_BUTTON = "Клип — совет"

NATIVE_AD_RULES = (
    "НАТИВНАЯ РЕКЛАМА. Бабушка отвечает на знакомую бытовую проблему. "
    "Начни с её заметного проявления и вопроса без бренда и упаковки. "
    "Предложи разные практические способы или разбери несколько случаев одной проблемы. "
    "Хотя бы один совет полезен сам по себе без покупки. Для каждого покажи действие и объясни, когда оно подходит. "
    "Покажи товар только в том шаге, где он нужен, как один из вариантов решения. "
    "Не переноси свойства товара на другие способы. Заверши наглядным результатом или полезной подсказкой. "
    "Для рецепта сохрани блюдо и порядок действий, добавь уместный самостоятельный приём. "
    "Не выдумывай личный опыт, универсальную совместимость, дозировки, частоту и способы применения. "
    "Не советуй смешивать средства или применять их вопреки инструкции. Сохрани явно заданные реплики.\n"
)


def product_in_scene(scene: dict) -> bool:
    """Older approved ads without a placement flag require their original product throughout."""
    meta = scene.get("prompt_meta_json") if isinstance(scene.get("prompt_meta_json"), dict) else {}
    return scene.get("advertising_product_required", meta.get("advertising_product_required")) is not False


ADVERTISING_SCRIPT_RULES = (
    "РЕКЛАМНЫЙ СЦЕНАРИЙ. Начни с узнаваемой бытовой ситуации, вопроса или маленькой проверки, результат которой хочется увидеть. "
    "Проведи эту ситуацию через весь ролик: каждый план добавляет действие, наблюдение или результат. "
    "Прочитай все реплики подряд голосом бабушки и сверь их с действиями в кадре. "
    "Убери пересказ движений, инструкции вроде «я держусь за ручку» и перечисление достоинств. "
    "Польза товара проявляется в действии. В речи нужна живая реакция или понятное бытовое следствие. "
    "Пусть обращение к коту связано с тем, что он делает или замечает. "
    "Если заявлено качество, покажи характерную деталь товара или обращение с ним в кадре. "
    "Оценка бабушки может остаться короткой личной реакцией. Не добавляй неподтверждённые характеристики. "
    "Финал отвечает на вопрос начала и естественно подводит к одному призыву. "
    "Дословно сохраняй финальную фразу и призыв, если пользователь их задал. "
    "Не заполняй требуемую длину повторами, протокольными деталями и общей похвалой.\n"
)

ADVICE_RULE = (
    "ВЫБРАНА ПОДАЧА СОВЕТ. Это исключение из правила единственного рассказчика: "
    "первая сцена — живой разговор взрослой дочери с бабушкой, обе видны в кадре вместе с Тимошей. "
    "Дочь (daughter, не внучка) задаёт вопрос о конкретной проблеме кампании и обращается к бабушке «Мам». "
    "Бабушка (grandma) отвечает по существу и объясняет, что покажет. Не пересказывай вопрос словами 'моя дочка спросила'. "
    "В сцене 1 верни dialogue_mode='multi' и dialogue=[{speaker:'daughter',text:'вопрос'},"
    "{speaker:'grandma',text:'ответ'}]; speech_ru объединяет эти две реплики. "
    "Дальше бабушка от первого лица наглядно решает именно эту проблему, товар участвует в решении. "
    "Не превращай бытовой совет в рецепт. В разговоре показывай проблему без рекламируемого товара. "
    "В production сохрани обе утверждённые реплики дословно и раздельные голоса; "
    "обычная проверка длительности и сокращение выполняются позже.\n"
)


def advice_dialogue(candidate: dict) -> list[dict]:
    raw = candidate.get("dialogue") if isinstance(candidate, dict) else None
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError("Для подачи «Совет» нужен вопрос дочери и ответ бабушки в первой сцене.")
    result = []
    for item, speaker in zip(raw, ("daughter", "grandma")):
        if not isinstance(item, dict) or item.get("speaker") != speaker or not str(item.get("text") or "").strip():
            raise ValueError("В первой сцене сначала говорит взрослая дочь, затем бабушка.")
        result.append({"speaker": speaker, "text": " ".join(str(item["text"]).split())})
    return result


def apply_advice_dialogue(scene: dict, dialogue: list[dict]) -> None:
    """Preserve speaker ownership through production and persistence."""
    from .pipeline import _append_dialogue_video_prompt_metadata
    text = " ".join(item["text"] for item in dialogue)
    scene.update(dialogue_mode="multi", dialogue=dialogue, dialogue_by_lang={"ru": dialogue},
                 text=text, speech_by_lang={"ru": text})
    scene["characters"] = list(dict.fromkeys(["daughter", "grandma", "cat", *(scene.get("characters") or [])]))
    scene["speech_plan_by_lang"] = {"ru": [dict(item, order=i, language="ru") for i, item in enumerate(dialogue, 1)]}
    # Rebuild spoken prompt from approved action to remove any model-invented monologue.
    action = scene.get("display_action") or scene.get("recipe_step") or "A daughter asks her mother for advice."
    from .advertising_generation import advertising_video_continuity_en
    prompt = f"8-second vertical 9:16 shot. {action} {advertising_video_continuity_en(scene)} No subtitles, no music."
    scene["video_prompt"] = _append_dialogue_video_prompt_metadata(prompt, dialogue, "ru", scene=scene)
    scene["video_prompt_by_lang"] = {"ru": scene["video_prompt"]}
    scene["speech_cues_by_lang"] = {}
