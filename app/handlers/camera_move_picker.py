"""Shared Telegram menu for choosing the camera instruction of a scene."""

from telegram import ReplyKeyboardMarkup

from ..camera_moves import CAMERA_MOVE_BUTTON, CAMERA_MOVE_GROUPS

MENU_KEY = "scene_camera_move_picker"
GROUP_BACK = "К группам движений"
MENU_CLOSE = "Закрыть выбор камеры"


def camera_menu_markup(state: dict, scope: str) -> ReplyKeyboardMarkup | None:
    menu = state.get(MENU_KEY) or {}
    if menu.get("scope") != scope:
        return None
    group = CAMERA_MOVE_GROUPS.get(menu.get("group"))
    rows = [[move.label] for move in group] + [[GROUP_BACK]] if group else [[label] for label in CAMERA_MOVE_GROUPS]
    return ReplyKeyboardMarkup([*rows, [MENU_CLOSE]], resize_keyboard=True)


def camera_menu_action(state: dict, scope: str, text: str) -> str | None:
    """Return a preset key, a menu action, or None for input outside this menu."""
    low = text.strip().casefold()
    if low == CAMERA_MOVE_BUTTON.casefold():
        state[MENU_KEY] = {"scope": scope}
        return "menu"
    menu = state.get(MENU_KEY) or {}
    if menu.get("scope") != scope:
        state.pop(MENU_KEY, None)
        return None
    if low == MENU_CLOSE.casefold():
        state.pop(MENU_KEY)
        return "close"
    if low == GROUP_BACK.casefold():
        menu.pop("group", None)
        return "menu"
    if not menu.get("group"):
        for label in CAMERA_MOVE_GROUPS:
            if low == label.casefold():
                menu["group"] = label
                break
    else:
        for move in CAMERA_MOVE_GROUPS[menu["group"]]:
            if low == move.label.casefold():
                state.pop(MENU_KEY)
                return move.key
    return "menu"
