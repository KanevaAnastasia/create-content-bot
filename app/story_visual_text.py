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
EXACT_LETTERING_LABEL = "Exact visible lettering"
_LETTERING_END = "Keep every other surface free of lettering, simulated writing and added text overlays."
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


def apply_scene_visual_text_policy(text: str, scene: dict, stage: str) -> str:
    mode = scene.get(MODE_KEY)
    if mode != LEARNING or not text.strip():
        return apply_story_visual_text_policy(text, mode)
    metadata = scene.get("prompt_meta_json")
    lettering = scene.get(APPROVED_LETTERING_KEY)
    if lettering is None and isinstance(metadata, dict):
        lettering = metadata.get(APPROVED_LETTERING_KEY)
    instruction = lettering.get(stage) if isinstance(lettering, dict) else None
    body = _LETTERING_BLOCK.sub("", text).strip()
    if not isinstance(instruction, str) or not instruction.strip() or re.search(r"[А-Яа-яЁё]", instruction):
        return apply_story_visual_text_policy(body, mode)
    body = clean_learning_visual_text(body).replace(LEARNING_VISUAL_TEXT_RULES, "")
    body = re.sub(r"\bno on[- ]screen text\b", "no added text overlays", body, flags=re.I).strip()
    instruction = " ".join(instruction.split()).rstrip(".")
    block = f"{EXACT_LETTERING_LABEL}: {instruction}. {_LETTERING_END}"
    return "\n\n".join(filter(None, (body, block)))
