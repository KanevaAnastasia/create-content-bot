"""Style references with matching captions and choice labels."""
import asyncio
from io import BytesIO
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .discipline_modes import ARCHIVE, MODE_KEY
from .storybook_visual_styles import STORYBOOK_STYLES
from .story_generation import STORY_VISUAL_STYLES

logger = logging.getLogger(__name__)
PREVIEW_BUTTON = "Показать примеры"
NEXT_BUTTON = "Дальше →"
PREVIOUS_BUTTON = "← Назад"
PAGE_KEY = "story_style_preview_page"
ROOT = Path(__file__).resolve().parent.parent
DISCIPLINE_SCENE_DIR = ROOT / "assets" / "story" / "discipline_scenes"
STYLES_PER_BOARD = 4
DESCRIPTIONS = {'Сухая акварель': 'мягкая рисованная фактура и лёгкая сепия.',
 'Ретро-мультфильм': 'угловатая графика, плоские формы, оливково-горчично-коралловая палитра.',
 'Книжная гуашь': 'тёплая фактурная иллюстрация из детской книги.',
 'Пластилиновый мультфильм': 'объёмные пластилиновые герои и миниатюрные декорации.',
 'Кукольный стоп-моушен': 'мягкие войлочные куклы, ткань и ручная фактура.',
 'Рисованная ретро-сказка': 'гуашевая мультипликация в духе старых рисованных сказок.',
 'Сумеречная акварель': 'глубокие синие тени, бумажная фактура и тёплый свет лампы.',
 'Светлая анимационная пастель': 'чистая мягкая 2D-анимация в солнечной пастельной гамме.',
 'Классический рисованный мультфильм': 'выразительный контур, плоский цвет и живая мультипликация.',
 'Фетровая аппликация': 'весь кадр собран из фетра, ткани и декоративных швов.',
 'Народная рисованная сказка': 'гуашь, деревянный быт и славянский растительный орнамент.',
 'Пастельные мелки': 'яркие живые штрихи масляной пастели на белой бумаге.',
 'Вязаная иллюстрация': 'весь кадр связан из пряжи с видимыми петлями и узелками.',
 'Минималистичный ретро-мультфильм': 'тонкий контур, светлый фон и лаконичная оранжево-бирюзовая '
                                     'палитра.'}


def catalog(session=None):
    history = (session or {}).get(MODE_KEY) == ARCHIVE
    return [(key, style) for key, style in STORY_VISUAL_STYLES.items()
            if key in STORYBOOK_STYLES or (style.get("preview_path") if history else style.get("reference_path"))]


def page_items(session=None):
    return [(i, key, style) for i, (key, style) in enumerate(catalog(session), 1)]


def choice_label(number, style):
    return f"{number}. {style['label']}"


def resolve_choice(text, session=None):
    # Global numbering also accepts a button from an earlier page.
    value = str(text or "").strip()
    for i, (_, style) in enumerate(catalog(session), 1):
        if value in {str(i), choice_label(i, style)}:
            return style['label']
    return value


def page_rows(session=None):
    rows = [[choice_label(number, style)] for number, _, style in page_items(session)]
    return rows + [["Основной"], [PREVIEW_BUTTON]]


def page_description(session=None):
    description = (
        "«Показать примеры» откроет листы со сценами Васи и Кнопки. Номер под кадром совпадает с номером кнопки."
        if (session or {}).get("selected_project_key") == "discipline"
        else "«Показать примеры» — примеры с номером, названием и описанием. Выберите одноимённую кнопку."
    )
    lines = ["Выберите стиль кадров ролика.", description, ""]
    for number, _, style in page_items(session):
        lines.append(f"{choice_label(number, style)} — {style.get('description') or DESCRIPTIONS.get(style['label'], '')}")
    lines.extend(["", "Основной — сохранить внешний вид персонажей проекта.",
                  "Выбранная стилистика будет единой для всего ролика."])
    return "\n".join(lines)


def _discipline_preview_board(tiles: list[tuple[str, Path]]) -> bytes:
    margin, gap = 24, 16
    image_width, image_height, label_height = 596, 336, 48
    row_height = image_height + label_height
    rows = (len(tiles) + 1) // 2
    board = Image.new("RGB", (2 * margin + 2 * image_width + gap, 2 * margin + rows * row_height + (rows - 1) * gap), "#f5efe5")
    draw = ImageDraw.Draw(board)
    font_path = ROOT / "fonts" / "CF-Manrope.ttf"
    for index, (label, path) in enumerate(tiles):
        x = margin + (index % 2) * (image_width + gap)
        y = margin + (index // 2) * (row_height + gap)
        with Image.open(path) as scene:
            preview = ImageOps.contain(scene.convert("RGB"), (image_width, image_height), Image.Resampling.LANCZOS)
        draw.rectangle((x, y, x + image_width - 1, y + row_height - 1), fill="#fffaf2")
        draw.rectangle((x, y, x + image_width - 1, y + image_height - 1), fill="#262024")
        board.paste(preview, (x + (image_width - preview.width) // 2, y + (image_height - preview.height) // 2))
        font = ImageFont.truetype(str(font_path), 26)
        while draw.textlength(label, font=font) > image_width - 24:
            font = ImageFont.truetype(str(font_path), font.size - 1)
        draw.text((x + 12, y + image_height + label_height // 2), label, font=font, fill="#282327", anchor="lm")
    output = BytesIO()
    board.save(output, format="JPEG", quality=92, optimize=True)
    return output.getvalue()


async def _send_discipline_style_boards(sender, session) -> bool:
    tiles = []
    for number, key, style in page_items(session):
        sample = DISCIPLINE_SCENE_DIR / f"{key}.jpg"
        if not sample.is_file():
            sample = ROOT / (style.get("preview_path") or style["reference_path"])
        tiles.append((choice_label(number, style), sample))
    primary = DISCIPLINE_SCENE_DIR / "primary.jpg"
    if primary.is_file():
        tiles.append(("Основной", primary))
    complete = True
    for start in range(0, len(tiles), STYLES_PER_BOARD):
        group = tiles[start:start + STYLES_PER_BOARD]
        try:
            board = await asyncio.to_thread(_discipline_preview_board, group)
            await sender(photo=board, caption="\n".join(label for label, _ in group), read_timeout=60, write_timeout=60)
        except Exception:
            complete = False
            logger.exception("discipline_style_board_delivery_failed first_style=%s", group[0][0])
    return complete


async def send_story_style_previews(message, session=None) -> bool:
    sender = getattr(message, "reply_photo", None)
    if not callable(sender):
        return False
    if (session or {}).get("selected_project_key") == "discipline":
        return await _send_discipline_style_boards(sender, session)
    complete = True
    for number, _, style in page_items(session):
        path = ROOT / (style.get('preview_path') or style['reference_path'])
        try:
            await sender(photo=path.read_bytes(),
                         caption=f"{choice_label(number, style)}\n{style.get('description') or DESCRIPTIONS.get(style['label'], '')}",
                         read_timeout=60, write_timeout=60)
        except Exception:
            complete = False
            logger.exception("story_style_preview_delivery_failed style=%s", style['label'])
    return complete
