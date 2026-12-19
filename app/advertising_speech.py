"""Editorial review and speech length checks for advertising drafts."""
import json
import re

from . import opening_hooks
from .advertising_style import ADVERTISING_SCRIPT_RULES, NATIVE_AD_RULES, advice_dialogue
from .llm_utils import GEMINI_MODEL_PROFILE_EDIT, TEXT_MODEL_PROFILE_SHORT, extract_json_object, gemini_generate_sync
from .prose_review import prose_issues
from .writing_style import with_writing_style


ADVICE_DIALOGUE_TOO_SHORT = "Диалог первой сцены слишком короткий; нужны законченные вопрос и ответ."


class SpeechLengthError(ValueError):
    """The model did not supply a sufficiently developed spoken phrase."""


class AdviceDialogueReviewRequired(SpeechLengthError):
    def __init__(self, scene_plan: dict):
        super().__init__(ADVICE_DIALOGUE_TOO_SHORT)
        self.scene_plan = scene_plan


def review_advertising_scene_speech(scenes: list[dict], context: dict, *, generate) -> None:
    """Review the spoken throughline and apply only validated speech edits."""
    brief = context["product_brief"]
    minimum = int(brief.get("speech_min_chars") or 0)
    owner_text = "\n".join((context["source_text"], str(brief.get("owner_comment") or "")))
    required_quotes = tuple(
        left or right for left, right in re.findall(r'«([^»]+)»|"([^"\n]+)"', owner_text)
    )
    draft = [
        {
            "scene": number,
            "action": scene.get("action") or scene.get("visual_description"),
            "speech_ru": scene["speech_ru"],
            "advertising_product_required": scene.get("advertising_product_required"),
        }
        for number, scene in enumerate(scenes, 1)
    ]
    advice_opening = brief.get("video_style") == "advice" and scenes[0].get("dialogue")
    if advice_opening:
        draft[0]["dialogue"] = advice_opening
    length = f"от {minimum} символов, без верхнего лимита" if minimum else "до 105 символов"
    prompt = with_writing_style(
        "РЕДАКТУРА РЕКЛАМНОГО РОЛИКА. Ты редактор озвучки. Вычитай весь черновик как одну устную историю.\n"
        + NATIVE_AD_RULES + ADVERTISING_SCRIPT_RULES
        + opening_hooks.hook_rules(opening_hooks.AD_REVIEW)
        + "Проверь, зачем дослушивать начало и что каждая реплика даёт по сравнению с уже видимым действием. "
        "Проверь, что у зрителя есть самостоятельный совет. Не добавляй рекламу в сцены с advertising_product_required=false. "
        "Замени слабые реплики. Оставь сильные дословно. Используй только утверждённые действия и факты из задания. "
        'Верни только исправления в JSON {"speech_edits": [{"scene": 2, "issue": "конкретный недостаток", "speech_ru": "новая реплика"}]}. '
        "Для сцены с двумя голосами вместо speech_ru верни dialogue с теми же двумя говорящими в том же порядке. "
        'При отсутствии недостатков верни {"speech_edits": []}. '
        f"Ограничение для реплики или двух голосов вместе: {length}.\n"
        + json.dumps({**context, "scenes": draft}, ensure_ascii=False)
    )
    problem = ""
    for _ in range(2):
        request = f"{prompt}\nИсправь предыдущий ответ редактора. {problem}" if problem else prompt
        raw = generate(request, model_profile=GEMINI_MODEL_PROFILE_EDIT)
        try:
            edits = extract_json_object(raw).get("speech_edits")
            if not isinstance(edits, list):
                raise ValueError("Редактор не вернул список исправлений.")
            updates = {}
            for edit in edits:
                number = edit.get("scene") if isinstance(edit, dict) else None
                if type(number) is not int or not 1 <= number <= len(scenes) or number in updates:
                    raise ValueError("Укажи существующие номера сцен без повторов.")
                if not str(edit.get("issue") or "").strip():
                    raise ValueError(f"Назови конкретный недостаток реплики сцены {number}.")
                original = scenes[number - 1]
                if number == 1 and advice_opening:
                    revised = advice_dialogue(edit)
                    text = " ".join(line["text"] for line in revised)
                    replacement = {"speech_ru": text, "dialogue": revised}
                else:
                    speech = edit.get("speech_ru")
                    text = " ".join(speech.split()) if isinstance(speech, str) else ""
                    replacement = {"speech_ru": text}
                if not text or len(text) < minimum or (not minimum and len(text) > 105):
                    raise ValueError(f"Сцена {number}. Сохрани условия длины реплики.")
                if any(quote in original["speech_ru"] and quote not in text for quote in required_quotes):
                    raise ValueError(f"Сцена {number}. Сохрани точную фразу из задания.")
                if prose_issues(text, protected_quotes=required_quotes):
                    raise ValueError(f"Сцена {number}. Исправь пунктуацию и речевые штампы.")
                updates[number] = replacement
        except ValueError as exc:
            problem = str(exc)
            continue
        for number, replacement in updates.items():
            scenes[number - 1].update(replacement)
        return
    raise ValueError(f"Редактура сценария не прошла проверку. {problem}")


def regenerate_advice_dialogue(scene: dict, context: dict, minimum: int) -> list[dict] | None:
    """Try two replacements for the dialogue without rewriting the scene."""
    from .advertising_generation import advertising_editorial_rules

    prompt = advertising_editorial_rules(context["product_brief"], context["source_text"]) + (
        opening_hooks.hook_rules(opening_hooks.AD)
        + "Перепиши только вопрос взрослой дочери и ответ бабушки в первой сцене. "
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
