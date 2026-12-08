"""Keep generated artwork and approved inscriptions separate from prompt prose."""

import re

from .discipline_modes import LEARNING, MODE_KEY


STORY_VISUAL_TEXT_RULES = (
    "Visual text policy: internal names and descriptions are metadata, never captions or labels to draw. "
    "Keep surfaces blank by default, including paper, signs and screens. Graphics and instructional text belong in editing. "
    "Preserve exact wording on a physical prop only when the user explicitly requested it or approved it in the prop reference. "
    "Use the original wording for either release."
)
LEARNING_VISUAL_TEXT_RULES = (
    "Flashcards, worksheets, documents and screens have blank surfaces. Use solid color marks or blocks to distinguish "
    "cards and represent screen content. Keep surfaces free of letters, digits and simulated writing. "
    "Instructional text is added in editing."
)
APPROVED_LETTERING_KEY = "story_approved_lettering"
WRITES_VISIBLE_TEXT_KEY = "writes_visible_text"
EXACT_LETTERING_LABEL = "Exact visible lettering"
DISCIPLINE_VISIBLE_TEXT_RULE = (
    "По умолчанию надписи на английском и одинаковы в русской и английской версиях. "
    "Запиши точный текст в двойных кавычках и укажи, где он виден. "
    "Сохрани написание, цифры и единицы из исходника. Числа и цитаты из источника не выдумывай. "
    "Если герой пишет от руки или печатает, запланируй отдельный конечный кадр с читаемым законченным текстом. "
    "Опиши итоговый ракурс в точке остановки камеры. "
)
DISCIPLINE_LETTERING_PLANNING = (
    f"Если зритель должен прочитать в самом кадре слово, надпись или число, заполни {APPROVED_LETTERING_KEY} у clip_visual. "
    "Ключи start, end и video задают отдельно старт, отдельный конечный кадр и движение. "
    "Для каждого нужного этапа дай короткое указание на английском. "
    + DISCIPLINE_VISIBLE_TEXT_RULE
    + f"Для письма или печати верни {WRITES_VISIBLE_TEXT_KEY}=true: в end помести законченную надпись, "
    "в video опиши её появление во время действия, а в cut_to_next зафиксируй конечный ракурс, руку и положение надписи в кадре. "
    "В start оставь только содержимое, которое уже видно до действия. "
    "Если нужен учебный пример, приведи конкретную пару и оставь перевод на английском в обеих версиях. "
    "Если текст меняется внутри клипа, зафиксируй порядок в video. При склейке повтори то же значение во всех кадрах, где оно должно быть видно. "
    "Ключ end используй, только если нужен отдельный конечный кадр. "
    "Где надписи не нужны, оставь поле пустым. Титры и субтитры относятся к монтажу. "
    "При правке сохрани точные надписи из предыдущего плана, если пользователь не просит менять их.\n"
)
_LETTERING_STAGES = {"start": "Стартовый кадр", "end": "Конечный кадр", "video": "В клипе"}
_QUOTED_LETTERING = re.compile(r'"[^"\n]+"|“[^”\n]+”')
_LETTERING_END = "Keep every other surface free of lettering, simulated writing and added text overlays."
_LITERAL_LETTERING_RULE = "Copy the quoted text character for character. Do not translate or transliterate it. Keep the original spelling, digits and case."
_LETTERING_BLOCK = re.compile(rf"{EXACT_LETTERING_LABEL}: .*?{re.escape(_LETTERING_END)}", re.S)
_LEGACY_STORY_TEXT_RULES = re.compile(r"Visual text policy: the language of this prompt,.*?a different inscription takes precedence\.", re.S)
_LEGACY_PROP_TEXT_RULES = (
    "Сохраняй только те надписи на предметах, которые нужны по описанию кадра или референсу самого предмета.",
    "Утверждённое оформление предметов, включая рисунок и надписи на самих предметах, сохранять по приложенным референсам. "
    "Это исключение из общего запрета текста: не добавлять субтитры, интерфейс и посторонние надписи поверх кадра.",
)
_UNWANTED_VISUAL_WRITING = re.compile(
    r"[^.!?\n]*(?:\b(?:кириллиц\w*|латиниц\w*|cyrillic|latin (?:lettering|script)|русск\w+\s+перевод\w*|"
    r"russian translation|text texture|неразборчив\w*\s+(?:\w+\s+){0,2}(?:букв\w*|строк\w*|фактур\w*|слов\w*))\b|"
    r"Монтаж может показать пример)[^.!?\n]*[.!?]?", re.IGNORECASE,
)


def story_visual_text_rules(mode: str | None) -> str:
    return LEARNING_VISUAL_TEXT_RULES if mode == LEARNING else STORY_VISUAL_TEXT_RULES


def _strip_legacy_visual_text_rules(text: str) -> str:
    text = _LEGACY_STORY_TEXT_RULES.sub("", text)
    for rule in _LEGACY_PROP_TEXT_RULES:
        text = text.replace(rule, "")
    return text


def clean_learning_visual_text(text: str) -> str:
    """Remove generated or legacy lettering requests from visual instructions only."""
    text = _strip_legacy_visual_text_rules(text).replace(STORY_VISUAL_TEXT_RULES, "")
    return _UNWANTED_VISUAL_WRITING.sub("", text).strip()


def apply_story_visual_text_policy(text: str, mode: str | None) -> str:
    clean = clean_learning_visual_text(text) if mode == LEARNING else _strip_legacy_visual_text_rules(text)
    if not text.strip() or (mode != LEARNING and clean == text):
        return text
    rule = story_visual_text_rules(mode)
    return clean.strip() if rule in clean else f"{clean.strip()}\n\n{rule}".strip()


def normalize_approved_lettering(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        stage: " ".join(instruction.strip().splitlines())
        for stage in _LETTERING_STAGES
        if isinstance(instruction := value.get(stage), str)
        and _QUOTED_LETTERING.search(instruction)
        and not re.search(r"[А-Яа-яЁё]", instruction)
    }


def scene_approved_lettering(scene: dict) -> dict[str, str]:
    if scene.get(MODE_KEY) != LEARNING and scene.get("project_slug") != "discipline":
        return {}
    metadata = scene.get("prompt_meta_json")
    lettering = scene.get(APPROVED_LETTERING_KEY)
    if lettering is None and isinstance(metadata, dict):
        lettering = metadata.get(APPROVED_LETTERING_KEY)
    return normalize_approved_lettering(lettering)


def format_scene_lettering(scene: dict) -> str:
    lettering = scene_approved_lettering(scene)
    return "\n".join(f"{_LETTERING_STAGES[stage]}. {instruction}" for stage, instruction in lettering.items())


def apply_scene_visual_text_policy(text: str, scene: dict, stage: str) -> str:
    mode = scene.get(MODE_KEY)
    if not text.strip() or (mode != LEARNING and scene.get("project_slug") != "discipline"):
        return apply_story_visual_text_policy(text, mode)
    body = _LETTERING_BLOCK.sub("", text).strip()
    lettering = scene_approved_lettering(scene)
    instruction = lettering.get(stage, "").rstrip(".")
    if stage == "video" and (ending := lettering.get("end")):
        instruction = ". ".join(filter(None, (instruction, f"At the end of the clip: {ending.rstrip('.')}")))
    if not instruction:
        return apply_story_visual_text_policy(body, mode)
    body = clean_learning_visual_text(body).replace(LEARNING_VISUAL_TEXT_RULES, "")
    body = re.sub(r"\bno (?:on[- ]screen|readable) text\b", "no added text overlays", body, flags=re.I).strip()
    body = re.sub(r"\bбез читаем(?:ого текста|ых надписей)\b", "без наложенных надписей", body, flags=re.I)
    block = f"{EXACT_LETTERING_LABEL}: {instruction}. {_LITERAL_LETTERING_RULE} {_LETTERING_END}"
    return "\n\n".join(filter(None, (body, block) if stage == "video" else (block, body)))
