"""Shared staging language for still frames and motion prompts."""

from textwrap import shorten

CAMERA_STAGING_RULES = (
    "Операторская постановка. Выбери ракурс по действию. Когда глубина помогает увидеть его, опиши три плана: "
    "передний план у объектива, герой или действие на среднем плане, узнаваемый задний план. "
    "Для наблюдения из дверного проёма поставь камеру снаружи комнаты и оставь край косяка перед объективом. "
    "Для взгляда через плечо оставь часть плеча наблюдателя у края кадра и покажи, на кого или на что он смотрит. "
    "Если в сцене уместен воздух или погода, назови реальный источник движения: сквозняк колышет занавеску, "
    "лист или снежинка пересекает пространство между объективом и героем. Укажи траекторию и момент, "
    "сохрани читаемыми лица, главные предметы и контакты рук. Не добавляй осадки, сквозняк и реквизит вразрез "
    "с местом, утверждённым исходником или ремаркой. Глубина и вторичное движение возможны с неподвижной камерой. "
    "Сохраняй композицию референса и правила формата.\n"
)

CAMERA_PROMPT_RULES = (
    "Carry the approved camera design into the actual prompts. In the still frame, describe the static viewpoint, "
    "near-lens edge or shoulder if planned, focal action plane and visible background. Describe only their positions at 0:00. "
    "In the video specify the planned trajectory and timing of wind, cloth, or a foreground particle when applicable. "
    "Maintain the sightline and keep the subject readable. For a locked camera, keep the frame fixed while those elements move. "
    "Respect approved framing, reference actions, exact user directions and mode constraints.\n"
)

SCENE_REVIEW_PLANNING = (
    "Для каждой сцены опиши performance_direction по-русски: что зритель замечает первым, "
    "какое действие и его результат нужно увидеть. В start_frame_state отдельно опиши неподвижную позу, расстояние "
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

SHOT_REVIEW_CHECKS = {
    "start": ("Проверить старт", "Ракурс, читаемость главного предмета и позу до первого движения."),
    "end": ("Проверить конец", "Положение героя и предметов после действия, тот же ракурс и опорные детали."),
    "video": ("Проверить в клипе", "Порядок действий, реакцию героя и последнюю позу перед склейкой."),
}

STILL_CAMERA_GUIDANCE = (
    'Когда это подходит сцене, выстрой глубину: близкий край косяка или плечо наблюдателя, '
    'главное действие в фокусе и различимый задний план. Соблюдай заданный ракурс и композицию референса.'
)

MOTION_CAMERA_GUIDANCE = (
    'Сохрани заданный ракурс, цель взгляда и глубину исходного кадра. Если в действии уже есть ветер '
    'или падающая частица, покажи движение ткани или траекторию между объективом и героем. '
    'Оставь главное действие видимым.'
)


def normalize_camera_design(value):
    if not isinstance(value, dict):
        return {}
    return {key: value[key].strip()[:500] for key in ('framing', 'foreground_motion')
            if isinstance(value.get(key), str) and value[key].strip()}


def apply_camera_design(scene, start_prompt, video_prompt):
    design = normalize_camera_design(scene.get('camera_design'))
    framing = design.get('framing')
    if start_prompt and framing and framing.casefold() not in start_prompt.casefold():
        start_prompt += f' Кадр на 0:00. {framing}'
    motion = design.get('foreground_motion')
    if video_prompt is not None and motion and motion.casefold() not in video_prompt.casefold():
        video_prompt += f' Foreground motion: {motion}'
    if video_prompt:
        for key, label in (("performance_direction", "Acting and attention"), ("cut_to_next", "Final pose for the edit")):
            planned = _scene_note(scene, key, width=500)
            if planned and planned not in video_prompt:
                video_prompt += f" {label}: {planned}"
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


def _review_composition(scene: dict) -> str:
    metadata = scene.get("prompt_meta_json")
    design = scene.get("camera_design") or (metadata.get("camera_design") if isinstance(metadata, dict) else None)
    return normalize_camera_design(design).get("framing", "")


def stage_start_frame_prompt(scene: dict, prompt: str) -> str:
    if not prompt or scene.get("start_frame_prompt_raw_mode"):
        return prompt
    state = _scene_note(scene, "start_frame_state", width=600)
    opening = f" Исходная поза и состояние предметов имеют приоритет. {state}" if state else ""
    return (
        "Стартовый кадр на 0:00, остановленный момент перед первым новым действием клипа."
        f"{opening} Покажи положение рук и предметов до первого контакта или изменения. "
        "Движение, следующая реакция и результат появятся уже в видео.\n\n"
        f"{prompt}"
    )


def format_scene_review(scenes: list[dict], index: int, *, stage: str) -> str:
    """Show the saved shot and its adjacent edit before a media approval."""
    scene = scenes[index]
    previous = scenes[index - 1] if index > 0 else {}
    following = scenes[index + 1] if index + 1 < len(scenes) else {}
    framing = _review_composition(scene)
    camera = _scene_note(scene, "camera_direction", "shot_type")
    action = _scene_note(scene, "display_action", "action", "visual_description", "recipe_step", width=360)
    direction = _scene_note(scene, "performance_direction", width=360)
    if not any((framing, camera, action, direction)):
        return ""

    previous_pose = _scene_note(previous, "cut_to_next", "display_action", "action")
    opening_pose = _scene_note(scene, "opening_match_pose")
    planned_entry = _scene_note(previous, "next_start_pose") if _scene_note(previous, "match_cut").lower() in MATCH_CUT_LABELS else ""
    outgoing = _scene_note(scene, "cut_to_next", "end_frame_prompt", "end_frame_prompt_ru")
    match = MATCH_CUT_LABELS.get(_scene_note(scene, "match_cut").lower())
    next_pose = (_scene_note(scene, "next_start_pose") if match else "") or _review_composition(following) or _scene_note(
        following, "display_action", "action", "visual_description", "recipe_step",
    )
    lines = [f"Сцена {index + 1}/{len(scenes)}. Режиссёрская и операторская задумка"]
    if action:
        lines.append(f"Действие. {action}")
    if direction and direction != action:
        lines.append(f"Акцент. {direction}")
    if framing or camera:
        lines.append(f"Камера. {framing or camera}")
    state = _scene_note(scene, "start_frame_state", width=360)
    if state:
        lines.append(f"Стартовая поза и предметы. {state}")
    if framing and camera and not camera.isascii() and camera.casefold() not in framing.casefold():
        lines.append(f"Ракурс. {camera}")
    if stage == "video":
        metadata = scene.get("prompt_meta_json")
        design = scene.get("camera_design") or (metadata.get("camera_design") if isinstance(metadata, dict) else None)
        motion = normalize_camera_design(design).get("foreground_motion")
        if motion:
            lines.append(f"Движение перед камерой. {motion}")
        if scene.get("day_story_foley"):
            sound = _scene_note(scene, "sound_design")
            if sound:
                lines.append(f"Звук на монтаже. {sound}")
    if index == 0:
        lines.append("Вход. Открытие ролика.")
    else:
        details = " ".join(dict.fromkeys(part for part in (previous_pose, opening_pose or planned_entry) if part))
        lines.append(f"Вход из сцены {index}. {details}".rstrip())
    if outgoing:
        lines.append(f"Конец плана. {outgoing}")
    if following:
        details = f"{match}. {next_pose}" if match and _scene_note(scene, "next_start_pose") else next_pose
        lines.append(f"В сцену {index + 2}. {details}".rstrip())
    else:
        lines.append("Финал ролика.")
    label, check = SHOT_REVIEW_CHECKS[stage]
    lines.append(f"{label}. {check}")
    return "\n".join(lines)
