"""Series-scoped visual and audio settings; never mutate global font defaults."""
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

HOLIDAY_THEME = "grandma_christmas"
THEME_KEY = "series_theme"
FORMAT_THEME_KEY = "format_theme"
HOLIDAY_FORMAT_LABEL = "Новогодний у бабушки"
_active_theme = ContextVar("series_render_theme", default="")
HOLIDAY_DECOR = (
    "Keep the same room decorated with a Soviet-era multicoloured electric garland, a Christmas tree decorated with "
    "vintage Soviet glass ornaments, and a window with falling snow outside. "
    "Use consistent placement of the same decorations throughout Grandma's kitchen. "
    "Show only the portions of these decorations that naturally fit behind the close foreground action. Never widen the camera to fit the whole tree, window or room into every shot."
)
HOLIDAY_DIRECTION = (
    "Art direction (visual only, never spoken). In EVERY scene and every start/end frame: "
    + HOLIDAY_DECOR + " Preserve the planned actions and characters. Do not generate lettering inside images."
)


def theme_from_session(session):
    if session.get(FORMAT_THEME_KEY) == HOLIDAY_THEME:
        return HOLIDAY_THEME
    series = session.get("series") or {}
    return series.get(THEME_KEY, "") if isinstance(series, dict) else ""


def sync_render_theme(session):
    theme = theme_from_session(session)
    for source in (session, session.get("production")):
        if not isinstance(source, dict):
            continue
        style = dict(source.get("overlay_title_style") or {})
        if theme:
            style[THEME_KEY] = theme
        else:
            style.pop(THEME_KEY, None)
        if style:
            source["overlay_title_style"] = style
        else:
            source.pop("overlay_title_style", None)


def apply_holiday_format(session, *, enabled=True):
    if enabled:
        session[FORMAT_THEME_KEY] = HOLIDAY_THEME
    elif not session.pop(FORMAT_THEME_KEY, None):
        return
    sync_render_theme(session)


def holiday_scene_prompt(session, prompt):
    if not prompt or theme_from_session(session) != HOLIDAY_THEME or HOLIDAY_DECOR in prompt:
        return prompt
    return f"{prompt}\n\nBackground direction (never spoken): {HOLIDAY_DECOR}"


def themed_fonts(func):
    """Scope both font measurement and ASS output to this render, including concurrent renders."""
    @wraps(func)
    def wrapped(*args, **kwargs):
        style = kwargs.get("title_style") or {}
        token = _active_theme.set(style.get(THEME_KEY, ""))
        try:
            return func(*args, **kwargs)
        finally:
            _active_theme.reset(token)
    return wrapped


def holiday_font(kind, language):
    if _active_theme.get() != HOLIDAY_THEME or language not in {"ru", "en"}:
        return None
    return ("SnowCapCyr", "snowcapcyr.otf") if kind == "dish" else ("Pudelinka", "pudelinka.ttf")


def holiday_music(style):
    if (style or {}).get(THEME_KEY) != HOLIDAY_THEME:
        return None
    path = Path(__file__).resolve().parents[1] / "assets/music/17-melodija.mp3"
    if not path.is_file():
        raise FileNotFoundError(f"Series music is missing: {path}")
    return str(path), 0.5


def holiday_music_filter(path):
    """Level the quiet holiday recording before applying background gain."""
    expected = Path(__file__).resolve().parents[1] / "assets/music/17-melodija.mp3"
    if path and Path(path).resolve() == expected.resolve():
        return "loudnorm=I=-16:TP=-2:LRA=7,"
    return ""


def holiday_dish_color(style):
    """Keep chosen colours, replacing white/near-white with festive red."""
    import re
    value = str((style or {}).get("title_color") or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        channels = [int(value[i:i + 2], 16) for i in (1, 3, 5)]
        if min(channels) < 220:
            return value
    return "#cd2b34"
