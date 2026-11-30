"""Shared staging language for still frames and motion prompts."""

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
    return start_prompt, video_prompt
