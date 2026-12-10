"""Shared staging language for still frames and motion prompts."""

import re
from textwrap import shorten

from .camera_moves import CAMERA_MOVES, CameraMove
from .generation_modes import (
    SYNTAX_PROVIDER_KLING, is_story_generation, kling_start_frame_cast, syntax_provider_for_scene_generation,
)
from .grandma_video_prompt import is_compact_grandma_video_prompt

CAMERA_PRESET_IDS = ", ".join(CAMERA_MOVES)
PREVIOUS_VIDEO_FRAME_KEY = "use_previous_video_last_frame"

CAMERA_STAGING_RULES = (
    "Операторская постановка. Выбери ракурс по действию. Когда глубина помогает увидеть его, опиши три плана: "
    "передний план у объектива, герой или действие на среднем плане, узнаваемый задний план. "
    "Для наблюдения из дверного проёма поставь камеру снаружи комнаты и оставь край косяка перед объективом. "
    "Для взгляда через плечо оставь часть плеча наблюдателя у края кадра и покажи, на кого или на что он смотрит. "
    "Для раскрытия из-за плеча или косяка начни с этого реального края близко к объективу. "
    "На конкретном действии плавно сдвинь камеру мимо края: он уходит за границу кадра и открывает нужное действие "
    "в той же комнате, по ту же сторону оси. Заранее укажи, что именно становится видно. "
    "Если поступок, взгляд и результат читаются в одном ракурсе, оставь камеру неподвижной. "
    "Для движения укажи, какое изменение в кадре помогает понять действие. "
    "Опиши по-русски, откуда, куда и когда движется камера и на чём останавливается. "
    "Выбирай по смыслу панораму, наезд, отъезд, боковое или обратное сопровождение, короткую дугу. "
    "Резкую панораму используй, когда она подхватывает быстрый поворот взгляда или бросок. "
    "Верхняя точка и подъём с отъездом уместны, если декорация и границы движения утверждены. "
    "Взгляд через плечо, кадр глазами героя, низкий ракурс и план на двоих описывают композицию. "
    "Для них тоже можно отдельно задать движение. Уважай явно утверждённую неподвижную камеру, "
    "фиксированные панели, стык непрерывного кадра и паузу на титр. "
    "Если в сцене уместен воздух или погода, назови реальный источник движения: сквозняк колышет занавеску, "
    "лист или снежинка пересекает пространство между объективом и героем. Укажи траекторию и момент, "
    "сохрани читаемыми лица, главные предметы и контакты рук. Не добавляй осадки, сквозняк и реквизит вразрез "
    "с местом, утверждённым исходником или ремаркой. Глубина и вторичное движение возможны с неподвижной камерой. "
    "Сохраняй композицию референса и правила формата. "
    "Для соседних планов одной локации зафиксируй источник, сторону, цвет, яркость света и направление теней. "
    "Переноси это описание в следующий план. Смену света между планами допускай только по действию или при явном "
    "переходе времени, с причиной в lighting_transition_reason. Поворот и движение камеры сами по себе свет не меняют.\n"
)

VIDEO_LIGHTING_LABEL = "Lighting continuity"
VIDEO_LIGHTING_CONTINUITY = (
    f"{VIDEO_LIGHTING_LABEL}: Keep the approved start frame's light sources, direction, shadows, white balance and exposure stable "
    "throughout the camera move and the end hold. No automatic exposure or color temperature shifts."
)

CAMERA_PROMPT_RULES = (
    "Follow the approved direction for this scene. Apply a default only to an unspecified detail. "
    "Show the action and its visible cause. START is one frozen composition before the first change: "
    "viewpoint, scale, gaze, hand position, visible props and light. For a doorway or shoulder reveal, put the actual "
    "edge near the lens and keep the approved action on the same axis. "
    "MOTION begins from that exact composition: give the trigger, gesture and result in order. Separate subject motion from "
    "camera motion. For a locked camera, only the approved elements move. With a camera preset, give timing and target "
    "only: selected_move takes priority and the renderer supplies the command. "
    "END, when requested, gives the final viewpoint and only the visible changes from START. For a reveal identify what "
    "becomes newly visible. Use each reference for its approved role: identity, style, blocking or matching a cut. "
    "Keep identities, prop state and lighting consistent. Reserve overlays for editing.\n"
)

SCENE_REVIEW_PLANNING = (
    "Верни camera_design с полями framing (исходная композиция), camera_motion (траектория камеры внутри клипа) "
    "и foreground_motion (что движется перед объективом). В camera_design.planned_move выбери один код из списка: "
    f"{CAMERA_PRESET_IDS}. "
    "Выбирай по действию, исходному ракурсу и монтажному стыку. При фиксированной композиции выбери static. "
    "Если выбран код, укажи в camera_motion только привязку к действию и нужную точку остановки, без второй команды камеры. "
    "Для особого движения вне каталога оставь planned_move пустым. Для такого движения в Kling добавь camera_prompt_en. "
    "Поле selected_move в новых планах не заполняй, оно сохраняется для ручного выбора. "
    "Для каждой сцены запиши в performance_direction главное, что зритель должен заметить, в одном-двух коротких "
    "предложениях. Видимые с начала детали перенеси в start_frame_state, framing или lighting; "
    "детали конца в cut_to_next, движущиеся детали в motion_timing. "
    "В start_frame_state отдельно опиши неподвижную позу, расстояние "
    "от руки до предмета и исходное состояние предметов за мгновение до первого нового действия клипа. "
    "Поза «садится» или «берёт» недостаточна: уточни, что сиденье ещё свободно или рука ещё не касается предмета. "
    "Если сцена открывается посреди уже идущего процесса, зафиксируй состояние до первого изменения в этом клипе. "
    "В cut_to_next укажи конечную позу, предмет или действие, "
    "на котором заканчивается план. Если соседний план подхватывает взгляд, жест, композицию или перекрытие, "
    "заполни match_cut (gaze, gesture, composition или occlusion) и next_start_pose, описывая неподвижное начало "
    "следующего плана. Для обычной склейки эти два поля оставь пустыми. В последней сцене опиши финальный образ. "
    "Сохраняй уже утверждённую мизансцену и ограничения режима.\n"
)

MATCH_CUT_LABELS = {
    "gaze": "Склейка по взгляду",
    "gesture": "Склейка по жесту",
    "composition": "Склейка по композиции",
    "occlusion": "Склейка через перекрытие",
}

_SHOT_LABELS = {
    "close-up": "Крупный план",
    "extreme close-up": "Сверхкрупный план",
    "tight medium close-up": "Плотный средне-крупный план",
    "medium close-up": "Средне-крупный план",
    "medium": "Средний план",
    "medium shot": "Средний план",
    "wide": "Общий план",
    "wide shot": "Общий план",
    "detail": "Деталь",
}
_CAMERA_LABELS = {
    "locked-off camera": "Камера неподвижна",
    "slow optical zoom-in within the existing frame": "Плавное приближение внутри кадра",
    "slow optical zoom-in": "Плавное приближение",
    "tracking shot": "Камера следует за героем",
    "pov shot": "Кадр глазами героя",
    "over-the-shoulder shot": "Съёмка через плечо",
    "gentle orbit shot": "Камера плавно огибает героя",
}

SHOT_REVIEW_CHECKS = {
    "start": ("Проверить старт", "Ракурс, читаемость главного предмета и позу до первого движения."),
    "end": ("Проверить конец", "Положение героя и предметов после действия, конечный ракурс и опорные детали."),
    "video": ("Проверить в клипе", "Порядок действий, реакцию героя и последнюю позу перед склейкой."),
}

STILL_CAMERA_GUIDANCE = (
    'Когда это подходит сцене, выстрой глубину: близкий край косяка или плечо наблюдателя, '
    'главное действие в фокусе и различимый задний план. Соблюдай заданный ракурс и композицию референса.'
)

MOTION_CAMERA_GUIDANCE = (
    'Начни с исходного ракурса. Выполни утверждённое движение камеры с заданным началом, траекторией и остановкой. '
    'Сохрани цель взгляда и глубину исходного кадра. Если в действии уже есть ветер '
    'или падающая частица, покажи движение ткани или траекторию между объективом и героем. '
    'Оставь главное действие видимым.'
)


def normalize_camera_design(value):
    if not isinstance(value, dict):
        return {}
    fields = ('framing', 'camera_motion', 'foreground_motion', 'camera_prompt_en', 'static_reason', 'end_framing')
    design = {
        key: value[key].strip()[:500]
        for key in fields if isinstance(value.get(key), str) and value[key].strip()
    }
    for key in ("planned_move", "selected_move"):
        if isinstance(value.get(key), str) and (preset := value[key].strip().lower()) in CAMERA_MOVES:
            design[key] = preset
    if isinstance(value.get("requires_end_frame"), bool):
        design["requires_end_frame"] = value["requires_end_frame"]
    return design


CAMERA_MOTION_LABELS = (('camera_motion', 'Approved camera movement'), ('foreground_motion', 'Foreground motion'))
CAMERA_MOVE_LABEL = CAMERA_MOTION_LABELS[0][1]
VIDEO_ACTION_TIMING_LABEL = 'Action timing'
VIDEO_VISUAL_PRIORITY_LABEL = 'Acting and attention'
VIDEO_CAMERA_ENDPOINT_LABEL = 'Camera endpoint'
_LANG_PREFIX = re.compile(r'^lang\s*[:=]\s*[a-z]{2,8}(?=\s|$)', re.IGNORECASE)


def selected_camera_move(scene: dict) -> CameraMove | None:
    return CAMERA_MOVES.get(scene_camera_design(scene).get("selected_move"))


def effective_camera_move(scene: dict) -> CameraMove | None:
    design = scene_camera_design(scene)
    return CAMERA_MOVES.get(design.get("selected_move") or design.get("planned_move"))


def story_camera_endpoint(scene: dict) -> str:
    if not is_story_generation(scene):
        return ""
    design = scene_camera_design(scene)
    if (scene.get("project_slug") != "discipline"
            and not (design.get("selected_move") or "requires_end_frame" in design)):
        return ""
    if (design.get("selected_move") or design.get("planned_move")) in {"static", "stationary_handheld"}:
        return ""
    return " ".join(design.get("end_framing", "").split())


def story_camera_reveal_allowed(scene: dict) -> bool:
    return bool(
        selected_camera_move(scene) or scene.get("story_camera_reveal_requested")
        or (story_camera_endpoint(scene) and story_requires_ending_still(scene))
    )


def story_requires_ending_still(scene: dict) -> bool:
    design = scene_camera_design(scene)
    if "requires_end_frame" in design:
        return design["requires_end_frame"]
    # Existing saved plans used end_framing itself to request the second image.
    return bool(story_camera_endpoint(scene))


def append_story_camera_endpoint(scene: dict, prompt: str) -> str:
    endpoint = story_camera_endpoint(scene)
    if not endpoint or not prompt:
        return prompt
    label = f"{VIDEO_CAMERA_ENDPOINT_LABEL}:"
    body = "\n".join(line for line in prompt.splitlines() if not line.startswith(label)).rstrip()
    end = f"{body}\n{label} {endpoint.rstrip('.')}."
    needs_still = scene.get("end_frame_requested")
    if needs_still is None:
        mode = scene.get("end_frame_mode")
        needs_still = mode != "none" if mode else story_requires_ending_still(scene)
    if needs_still:
        end += " Match the ending keyframe and reveal only its planned subject and setting."
    return end


def select_camera_move(scene: dict, key: str) -> CameraMove:
    move = CAMERA_MOVES[key]
    scene["camera_design"] = {**scene_camera_design(scene), "selected_move": key}
    return move


def _strip_camera_move_lines(scene: dict, prompt: str) -> str:
    design = scene_camera_design(scene)
    # Older prompts sometimes embedded the camera annotation after the action
    # on the same line. Exact matches keep the surrounding prose intact.
    commands = [move.command for move in CAMERA_MOVES.values()]
    commands.extend(' '.join(design.get(key, '').split()) for key in ("camera_motion", "camera_prompt_en"))
    for command in sorted(filter(None, commands), key=len, reverse=True):
        prompt = prompt.replace(f"{CAMERA_MOVE_LABEL}: {command}", "")
    return re.sub(
        r"^[ \t]*(?:Approved camera movement|Camera movement|Camera motion):[^\r\n]*(?:\r?\n|$)",
        "", prompt, flags=re.MULTILINE | re.IGNORECASE,
    ).strip()


def strip_camera_move_for_composition(scene: dict, prompt: str) -> str:
    """Make re-composition safe for prompts that already have a camera prefix."""
    if not effective_camera_move(scene):
        return prompt
    prompt = prompt.strip()
    token = _LANG_PREFIX.match(prompt)
    body = _strip_camera_move_lines(scene, prompt[token.end():].lstrip() if token else prompt)
    return "\n".join(filter(None, (token[0] if token else "", body)))


def prefix_camera_move(scene: dict, prompt: str, *, allow_planned: bool = True) -> str:
    # Compact production prompts already express the planned camera in one line.
    move = (
        effective_camera_move(scene)
        if allow_planned and not is_compact_grandma_video_prompt(prompt)
        else selected_camera_move(scene)
    )
    if not move or not prompt.strip():
        return prompt
    clean = strip_camera_move_for_composition(scene, prompt)
    token = _LANG_PREFIX.match(clean)
    body = clean[token.end():].lstrip() if token else clean
    return "\n".join(filter(None, (token[0] if token else "", f"{CAMERA_MOVE_LABEL}: {move.command}", body)))


def apply_production_camera_moves(scenes: list[dict]) -> list[dict]:
    """Keep the saved video prompts in sync with the approved scene plan."""
    for scene in scenes:
        if not effective_camera_move(scene):
            continue
        if isinstance(scene.get("video_prompt"), str):
            scene["video_prompt"] = prefix_camera_move(scene, scene["video_prompt"])
        if isinstance(scene.get("video_prompt_by_lang"), dict):
            scene["video_prompt_by_lang"] = {
                language: prefix_camera_move(scene, prompt)
                for language, prompt in scene["video_prompt_by_lang"].items()
            }
    return scenes


def append_approved_motion(scene: dict, prompt: str) -> str:
    if not prompt:
        return prompt
    design = scene_camera_design(scene)
    for key, label in CAMERA_MOTION_LABELS:
        if key == 'camera_motion' and (design.get('selected_move') or design.get('planned_move')):
            continue
        motion = ' '.join(design.get(key, '').split())
        if motion:
            line = f'{label}: {motion}'
            # Normalize the inline annotation used by older plans and prompt formatting.
            prompt = '\n'.join(
                part for part in prompt.replace(line, '').splitlines() if not part.strip().startswith(f'{label}: ')
            )
            prompt = '\n'.join(filter(None, (prompt.strip(), line)))
    return prefix_camera_move(scene, prompt)


def kling_scene_motion_prompt(scene: dict, language: str, prompt: str, *, provider: str | None = None) -> str:
    overrides = scene.get('video_prompt_raw_by_lang')
    raw = isinstance(overrides, dict) and overrides.get(language)
    if not raw and is_story_generation(scene):
        from .story_visual_text import apply_scene_visual_text_policy

        prompt = append_story_video_priority(scene, prompt)
        prompt = append_story_camera_endpoint(scene, prompt)
        prompt = apply_scene_visual_text_policy(prompt, scene, "video")
    if effective_camera_move(scene):
        return prefix_camera_move(scene, prompt, allow_planned=not raw)
    if provider is None:
        provider = SYNTAX_PROVIDER_KLING if is_story_generation(scene) else syntax_provider_for_scene_generation(scene, scene)
    if provider != SYNTAX_PROVIDER_KLING or raw:
        return prompt
    design = scene_camera_design(scene)
    english = ' '.join(design.get('camera_prompt_en', '').split())
    if prompt and english and design.get('camera_motion'):
        if scene.get('generation_mode') == 'story' and not story_camera_reveal_allowed(scene):
            from .story_generation import _safe_story_camera_direction

            english = _safe_story_camera_direction(english)
        label = CAMERA_MOTION_LABELS[0][1]
        line = f'{label}: {english}'
        prompt = append_approved_motion(scene, prompt).replace(f'{label}: {" ".join(design["camera_motion"].split())}', '')
        prompt = prompt.replace(line, '').strip()
        tokens = prompt.split(maxsplit=1)
        if tokens and tokens[0].lower() in {f'lang:{language}', f'lang={language}'}:
            return '\n'.join((tokens[0], line, *tokens[1:]))
        return '\n'.join(filter(None, (line, prompt)))
    if scene.get('generation_mode') == 'story' and not story_camera_reveal_allowed(scene):
        design = scene_camera_design(scene)
        if motion := design.get('camera_motion'):
            from .story_generation import _safe_story_camera_direction

            if (safe_motion := _safe_story_camera_direction(motion)) != motion:
                cleaned = prompt.replace(f'Approved camera movement: {motion}', '').strip()
                scene = {**scene, 'camera_design': {**design, 'camera_motion': safe_motion}}
                return append_approved_motion(scene, cleaned)
    return append_approved_motion(scene, prompt)


def update_kling_camera_design_from_feedback(scene: dict, prompt: str) -> None:
    if not is_story_generation(scene) and syntax_provider_for_scene_generation(scene, scene) != SYNTAX_PROVIDER_KLING:
        return
    motion_keys = {label.casefold(): key for key, label in CAMERA_MOTION_LABELS}
    changes = {}
    for line in prompt.splitlines():
        label, separator, value = line.partition(':')
        if separator and (key := motion_keys.get(label.strip().casefold())):
            changes[key] = value.strip()
    if changes:
        design = scene_camera_design(scene)
        if effective_camera_move(scene) or changes.get('camera_motion') == design.get('camera_prompt_en'):
            changes.pop('camera_motion')
        elif changes.get('camera_motion'):
            design.pop('camera_prompt_en', None)
        scene['camera_design'] = {**design, **normalize_camera_design(changes)}


def apply_camera_design(scene, start_prompt, video_prompt):
    design = scene_camera_design(scene)
    framing = design.get('framing')
    if start_prompt and framing and framing.casefold() not in start_prompt.casefold():
        start_prompt += f' Кадр на 0:00. {framing}'
    if video_prompt is not None:
        for key, label in (("performance_direction", VIDEO_VISUAL_PRIORITY_LABEL), ("cut_to_next", "Final pose for the edit")):
            planned = _scene_note(scene, key, width=500)
            if video_prompt and planned and planned not in video_prompt:
                video_prompt += f" {label}: {planned}"
        video_prompt = append_approved_motion(scene, video_prompt)
    return start_prompt, video_prompt


def _scene_note(scene: dict, *keys: str, width: int = 220) -> str:
    metadata = scene.get("prompt_meta_json")
    for key in keys:
        value = scene.get(key) or (metadata.get(key) if isinstance(metadata, dict) else None)
        if isinstance(value, str) and value.strip() and value.strip().casefold() != "пусто":
            normalized = " ".join(value.split())
            if len(normalized) <= width:
                return normalized
            return shorten(normalized, width=width, placeholder="…")
    return ""


def append_story_video_priority(scene: dict, prompt: str) -> str:
    priority = _scene_note(scene, "performance_direction", width=500)
    if not prompt.strip() or not priority:
        return prompt
    line = f"{VIDEO_VISUAL_PRIORITY_LABEL}: {priority}"
    # Older saved prompts have the same instruction inline, including after
    # filters that collapse whitespace. Keep it on its own protected line.
    body = prompt.replace(line, "").strip()
    return "\n".join(filter(None, (body, line)))


def scene_camera_design(scene: dict) -> dict:
    metadata = scene.get("prompt_meta_json")
    design = scene.get("camera_design") or (metadata.get("camera_design") if isinstance(metadata, dict) else None)
    return normalize_camera_design(design)


def format_camera_summary(scene: dict) -> str:
    design = scene_camera_design(scene)
    shot = _scene_note(scene, "shot_type", width=55)
    framing = _SHOT_LABELS.get(shot.lower(), shot) or shorten(design.get("framing", ""), width=90, placeholder="…")
    move = effective_camera_move(scene)
    if move:
        motion = move.label
    else:
        cue = design.get("camera_motion") or _scene_note(scene, "camera_direction", width=95)
        motion = _CAMERA_LABELS.get(cue.lower().rstrip("."), cue)
        motion = shorten(motion, width=95, placeholder="…")
    parts = dict.fromkeys(part.rstrip(".") for part in (framing, motion) if part)
    return ". ".join(parts) + "." if parts else ""


def format_scene_priority(scene: dict) -> str:
    priority = _scene_note(scene, "performance_direction", width=500)
    action = _scene_note(scene, "display_action", "action", "visual_description", "recipe_step", width=500)
    if not priority or priority.rstrip(".") == action.rstrip("."):
        return ""
    return f"Что важно. {shorten(priority, width=180, placeholder='…')}"


def next_shot_match(scene: dict) -> tuple[str, str] | None:
    kind = str(scene.get("match_cut") or "").strip().lower()
    pose = " ".join(str(scene.get("next_start_pose") or "").split())[:500]
    if kind in MATCH_CUT_LABELS and pose and str(scene.get("cut_to_next") or "").strip():
        return kind, pose
    return None


def previous_video_frame_is_planned(previous: dict, scene: dict) -> bool:
    """Distinguish a literal continuation from a matched cut in a new shot."""
    if not (
        isinstance(scene, dict)
        and scene.get(PREVIOUS_VIDEO_FRAME_KEY) is True
        and is_story_generation(scene)
        and isinstance(previous, dict)
        and next_shot_match(previous)
        and not scene.get("location_transition")
        and not scene.get("lighting_transition_reason")
        and not scene.get("start_frame_prompt_raw_mode")
        and not scene.get("scene_start_character_additions")
    ):
        return False
    model = _scene_note(scene, "model", "video_model")
    if model and not model.casefold().startswith("kling"):
        return False
    references = scene.get("scene_user_reference_images_by_kind")
    if isinstance(references, dict) and references.get("start"):
        return False
    for key in ("location", "time_period", "location_segment", "story_visual_style_key", "aspect_ratio"):
        before, after = _scene_note(previous, key), _scene_note(scene, key)
        if before and after and before.casefold() != after.casefold():
            return False
    previous_cast = previous.get("characters")
    opening_cast = kling_start_frame_cast(scene)
    if opening_cast is None:
        opening_cast = scene.get("characters")
    if isinstance(previous_cast, list) and isinstance(opening_cast, list) and set(previous_cast) != set(opening_cast):
        return False
    from .story_visual_text import scene_approved_lettering

    return scene_approved_lettering(previous).get("end", []) == scene_approved_lettering(scene).get("start", [])


def format_end_frame_purpose(scene: dict, *, has_next_scene: bool = True) -> str:
    if scene.get("end_frame_requested") is False:
        return ""
    match = next_shot_match(scene) if has_next_scene else None
    if match:
        kind, pose = match
        return f"Зачем нужен конечный кадр. {MATCH_CUT_LABELS[kind]}. {shorten(pose, width=220, placeholder='…')}"
    from .story_visual_text import scene_approved_lettering

    if scene_approved_lettering(scene).get("end"):
        return "Зачем нужен конечный кадр. Показать читаемую надпись в композиции, на которой заканчивается движение камеры."
    if endpoint := story_camera_endpoint(scene):
        return f"Конечный ракурс камеры. {shorten(endpoint, width=220, placeholder='…')}"
    if not is_story_generation(scene.get("generation_mode")) or not scene.get("end_frame_requested"):
        return ""
    if not _scene_note(scene, "end_frame_prompt", "end_frame_prompt_ru"):
        return ""
    opening = kling_start_frame_cast(scene)
    arriving = [name for name in scene.get("characters", []) if name not in opening] if opening is not None else []
    if arriving:
        labels = scene.get("story_character_labels") or {}
        names = ", ".join(str(labels.get(name) or name) for name in arriving)
        return f"Зачем нужен конечный кадр. Показать, где в конце сцены окажутся вошедшие персонажи ({names})."
    return "Зачем нужен конечный кадр. Зафиксировать позу и положение предметов к концу действия."


def _review_composition(scene: dict) -> str:
    return scene_camera_design(scene).get("framing", "")


_START_FRAME_STAGE_HEADER = "Стартовый кадр на 0:00, остановленный момент перед первым новым действием клипа."


def stage_start_frame_prompt(scene: dict, prompt: str) -> str:
    if not prompt or scene.get("start_frame_prompt_raw_mode"):
        return prompt
    heading, separator, body = prompt.partition("\n\n")
    if separator and heading.startswith(_START_FRAME_STAGE_HEADER):
        prompt = body
    state = _scene_note(scene, "start_frame_state", width=600)
    opening = f" Исходная поза и состояние предметов имеют приоритет. {state}" if state and state.casefold() not in prompt.casefold() else ""
    light = _scene_note(scene, "lighting", width=500) if is_story_generation(scene) else ""
    if light and light.casefold() not in prompt.casefold():
        opening += f" Освещение стартового кадра. {light}"
    return (
        _START_FRAME_STAGE_HEADER
        + f"{opening} Покажи положение рук и предметов до первого контакта или изменения. "
        "Движение, следующая реакция и результат появятся уже в видео.\n\n"
        f"{prompt}"
    )


def stage_end_frame_prompt(scene: dict, prompt: str) -> str:
    if not prompt or scene.get("end_frame_prompt_raw_mode") or not is_story_generation(scene):
        return prompt
    pose = _scene_note(scene, "cut_to_next", width=500)
    if pose and pose.casefold() not in prompt.casefold():
        prompt = f"{prompt}\n\nКонечная позиция в текущей сцене. {pose}"
    light = _scene_note(scene, "lighting", width=500)
    if light and light.casefold() not in prompt.casefold():
        prompt += f"\n\nОсвещение то же, что на старте. {light}"
    from .story_visual_text import scene_approved_lettering

    endpoint = story_camera_endpoint(scene)
    has_lettering = bool(scene_approved_lettering(scene).get("end"))
    if not endpoint and not has_lettering:
        return prompt
    camera_label = "Камера в конечном кадре."
    prompt = "\n".join(line for line in prompt.splitlines() if not line.startswith(camera_label)).rstrip()
    lettering_framing = ""
    if has_lettering and not endpoint:
        move = effective_camera_move(scene)
        cue = "" if selected_camera_move(scene) else scene_camera_design(scene).get("camera_motion", "")
        lettering_framing = " ".join(part for part in (move.label + "." if move else "", cue) if part)
    camera = " ".join(
        part.rstrip(".") + "." for part in (
            camera_label, "Покажи неподвижную композицию в точке остановки камеры.",
            "Надпись целиком видна и читаема." if has_lettering else "", endpoint, lettering_framing,
        ) if part
    )
    return f"{prompt}\n\n{camera}"


def format_scene_review(scenes: list[dict], index: int, *, stage: str) -> str:
    """Show the saved shot and its adjacent edit before a media approval."""
    scene = scenes[index]
    previous = scenes[index - 1] if index > 0 else {}
    following = scenes[index + 1] if index + 1 < len(scenes) else {}
    story = is_story_generation(scene.get("generation_mode"))
    purpose = format_end_frame_purpose(
        scene, has_next_scene=index + 1 < len(scenes) and not previous_video_frame_is_planned(scene, following),
    )
    design = scene_camera_design(scene)
    framing = design.get("framing")
    move = effective_camera_move(scene)
    camera_motion = move.label if move else design.get("camera_motion")
    camera = _scene_note(scene, "camera_direction", "shot_type")
    action = _scene_note(scene, "display_action", "action", "visual_description", "recipe_step", width=360)
    direction = _scene_note(scene, "performance_direction", width=360)
    if not any((framing, camera, action, direction, camera_motion, design.get('foreground_motion'), purpose)):
        return ""

    previous_pose = _scene_note(previous, "cut_to_next", "display_action", "action")
    opening_pose = _scene_note(scene, "opening_match_pose")
    planned_entry = _scene_note(previous, "next_start_pose") if _scene_note(previous, "match_cut").lower() in MATCH_CUT_LABELS else ""
    outgoing = _scene_note(scene, "cut_to_next", "end_frame_prompt", "end_frame_prompt_ru")
    match = MATCH_CUT_LABELS.get(_scene_note(scene, "match_cut").lower())
    next_pose = (_scene_note(scene, "next_start_pose") if match else "") or _review_composition(following) or _scene_note(
        following, "display_action", "action", "visual_description", "recipe_step",
    )
    title = "Задумка сцены" if story else "Режиссёрская и операторская задумка"
    lines = [f"Сцена {index + 1}/{len(scenes)}. {title}"]
    if action:
        lines.append(f"Действие. {action}")
    if not story and direction and direction != action:
        lines.append(f"Акцент. {direction}")
    camera_summary = format_camera_summary(scene) if story else framing or camera
    if camera_summary:
        lines.append(f"Камера. {camera_summary}")
    priority = format_scene_priority(scene) if story else ""
    if priority:
        lines.append(priority)
    state = _scene_note(scene, "start_frame_state", width=360)
    if state:
        lines.append(f"Стартовая поза и предметы. {state}")
    if camera_motion and not story:
        lines.append(f"Движение камеры. {camera_motion}")
    if not story and not camera_motion and framing and camera and not camera.isascii() and camera.casefold() not in framing.casefold():
        lines.append(f"Ракурс. {camera}")
    if stage in {"start", "video"} and design.get("foreground_motion"):
        lines.append(f"Движение перед камерой. {design['foreground_motion']}")
    if stage == "video":
        if scene.get("day_story_foley"):
            sound = _scene_note(scene, "sound_design")
            if sound:
                lines.append(f"Звук на монтаже. {sound}")
    if index == 0 and not story:
        lines.append("Вход. Открытие ролика.")
    elif index > 0:
        if previous_video_frame_is_planned(previous, scene):
            lines.append(f"Старт. Последний кадр видео сцены {index}.")
        details = opening_pose or planned_entry or previous_pose if story else " ".join(
            dict.fromkeys(part for part in (previous_pose, opening_pose or planned_entry) if part)
        )
        if details:
            lines.append(f"Вход из сцены {index}. {details}")
    if outgoing:
        lines.append(f"Конец плана. {outgoing}")
    if purpose:
        lines.append(purpose)
    if following and not (purpose and match):
        details = f"{match}. {next_pose}" if match and _scene_note(scene, "next_start_pose") else next_pose
        lines.append(f"В сцену {index + 2}. {details}".rstrip())
    elif not following:
        lines.append("Финал ролика.")
    label, check = SHOT_REVIEW_CHECKS[stage]
    lines.append(f"{label}. {check}")
    return "\n".join(lines)
