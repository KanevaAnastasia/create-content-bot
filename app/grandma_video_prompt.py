"""Short video prompts for single-speaker Grandma Kitchen recipe shots."""

import re

from .grandma_kitchen import KITCHEN_COLOR_CONTINUITY
from .multilingual import language_name


_MOTION_FORMAT = re.compile(r"Action:[ \t]*(?P<action>[^\r\n]+)\r?\nCamera:[ \t]*(?P<camera>[^\r\n]+)")
_VOICE_PREFIX = "Voice: same warm elderly Grandma,"


def build_compact_grandma_video_prompt(motion: str, speech: str, language: str) -> str | None:
    match = _MOTION_FORMAT.fullmatch(motion.strip())
    if not match or not speech.strip():
        return None
    action, camera = (part.strip() for part in match.groups())
    if not action or not camera or len(action) > 750 or len(camera) > 220:
        return None
    voice = f"{_VOICE_PREFIX} neutral {language_name(language)}, natural pace and accurate lip sync."
    return "\n".join((
        f"lang:{language}", action, f"Camera: {camera}",
        f"Keep the start-frame cartoon cast and set. {KITCHEN_COLOR_CONTINUITY} No captions or music.",
        voice, f"CHARACTERS SPEAKS: {speech.strip()}",
    ))


def is_compact_grandma_video_prompt(prompt: str) -> bool:
    lines = prompt.strip().splitlines()
    return (
        len(lines) >= 5
        and any(line.startswith("Camera: ") for line in lines)
        and lines[-2].startswith(_VOICE_PREFIX)
        and lines[-1].startswith("CHARACTERS SPEAKS: ")
    )


def localize_compact_grandma_video_prompt(prompt: str, language: str, speech: str) -> str:
    """Keep edited motion and delivery, restoring the language and its approved line."""
    lines = prompt.strip().splitlines()
    tag = re.compile(r"^lang[:=][^\s]+", re.IGNORECASE)
    if tag.match(lines[0]):
        lines[0] = tag.sub(f"lang:{language}", lines[0], count=1)
    else:
        lines.insert(0, f"lang:{language}")
    lines[-2] = re.sub(r"(neutral )[^,]+", rf"\g<1>{language_name(language)}", lines[-2], count=1)
    if speech:
        lines[-1] = f"CHARACTERS SPEAKS: {speech}"
    return "\n".join(lines)
