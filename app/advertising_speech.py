"""Check that draft speech is developed enough, without an upper length limit."""
import json

from .advertising_style import advice_dialogue
from .llm_utils import TEXT_MODEL_PROFILE_SHORT, extract_json_object, gemini_generate_sync


ADVICE_DIALOGUE_TOO_SHORT = "Диалог первой сцены слишком короткий; нужны законченные вопрос и ответ."


class SpeechLengthError(ValueError):
    """The model did not supply a sufficiently developed spoken phrase."""


class AdviceDialogueReviewRequired(SpeechLengthError):
    def __init__(self, scene_plan: dict):
        super().__init__(ADVICE_DIALOGUE_TOO_SHORT)
        self.scene_plan = scene_plan


def regenerate_advice_dialogue(scene: dict, context: dict, minimum: int) -> list[dict] | None:
    """Try two replacements for the dialogue without rewriting the scene."""
    from .advertising_generation import advertising_editorial_rules

    prompt = advertising_editorial_rules(context["product_brief"], context["source_text"]) + (
        "Перепиши только вопрос взрослой дочери и ответ бабушки в первой сцене. "
        f"Вместе реплики должны содержать не менее {minimum} символов с пробелами. "
        "Дочь обращается «Мам» и спрашивает о конкретной проблеме, бабушка отвечает по существу и объясняет, что покажет. "
        "Сохрани действие в кадре, смысл рекламной идеи и факты о товаре. Добавляй конкретные детали по смыслу. "
        'Верни JSON {"dialogue":[{"speaker":"daughter","text":"вопрос"},{"speaker":"grandma","text":"ответ"}]}.\n'
        + json.dumps({**context, "scene": scene}, ensure_ascii=False)
    )
    for _ in range(2):
        raw = gemini_generate_sync(prompt, model_profile=TEXT_MODEL_PROFILE_SHORT)
        try:
            dialogue = advice_dialogue(extract_json_object(raw))
        except ValueError:
            continue
        if len(" ".join(item["text"] for item in dialogue)) >= minimum:
            return dialogue
    return None


def validate_scene_speech(scenes: list[dict], brief: dict) -> None:
    minimum = int(brief.get("speech_min_chars") or 0)
    if not minimum:
        return
    for attempt in range(3):
        invalid = []
        for index, scene in enumerate(scenes):
            text = " ".join(str(scene.get("speech_ru") or "").split())
            scene["speech_ru"] = text
            if len(text) < minimum:
                invalid.append({"index": index, "text": text, "actual_length": len(text), "action": scene.get("action")})
        if not invalid:
            return
        prompt = (
            f"Разверни короткие рекламные реплики бабушки: каждая должна содержать не менее {minimum} символов "
            "с пробелами. Верхнего лимита на этом этапе НЕТ. Не подгоняй под точное число символов. "
            "Нужны живые законченные фразы по смыслу сцены, без воды, обрывков, выдуманных свойств и отзывов. "
            "Сокращение под длительность видео будет позже. Для каждого индекса предложи три варианта. "
            "Верни JSON {\"phrases\": [{\"index\": 0, \"candidates\": [\"...\", \"...\", \"...\"]}]}.\n"
            + json.dumps({"product": brief, "phrases": invalid}, ensure_ascii=False)
        )
        from .advertising_generation import advertising_editorial_rules
        prompt = advertising_editorial_rules(brief) + prompt
        data = extract_json_object(gemini_generate_sync(prompt, model_profile=TEXT_MODEL_PROFILE_SHORT))
        allowed = {item["index"] for item in invalid}
        for item in data.get("phrases", []):
            if not isinstance(item, dict):
                continue
            raw_index = item.get("index")
            if isinstance(raw_index, bool) or not str(raw_index).isdigit():
                continue
            index = int(raw_index)
            if index not in allowed:
                continue
            candidates = item.get("candidates")
            candidates = candidates if isinstance(candidates, list) else [item.get("text")]
            for value in candidates:
                if not isinstance(value, str):
                    continue
                text = " ".join(value.split())
                if len(text) >= minimum:
                    scenes[index]["speech_ru"] = text
                    allowed.remove(index)
                    break
    if any(len(scene["speech_ru"]) < minimum for scene in scenes):
        raise SpeechLengthError("Нейросеть вернула слишком короткие реплики. Данные товара исправлять не нужно.")
