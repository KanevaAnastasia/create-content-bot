"""Video camera presets based on the movement index at https://aicameramovements.com/."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CameraMove:
    key: str
    label: str
    command: str


CAMERA_MOVE_GROUPS = {
    "Панорама и наклон": (
        CameraMove("static", "Неподвижная камера", "Lock the camera for the entire shot. Hold the original framing and focal length."),
        CameraMove("pan_right", "Панорама вправо", "Pivot smoothly to the right from a fixed position, keeping the horizon level."),
        CameraMove("pan_left", "Панорама влево", "Pivot smoothly to the left from a fixed position, keeping the horizon level."),
        CameraMove("whip_pan_right", "Резкая панорама вправо", "Whip-pan right with brief directional blur, then settle on a clear shot."),
        CameraMove("whip_pan_left", "Резкая панорама влево", "Whip-pan left with brief directional blur, then settle on a clear shot."),
        CameraMove("tilt_up", "Наклон вверх", "Tilt the lens upward on a fixed mount with no change in camera height."),
        CameraMove("tilt_down", "Наклон вниз", "Tilt the lens downward on a fixed mount with no change in camera height."),
    ),
    "Зум и объектив": (
        CameraMove("slow_zoom_in", "Медленное приближение зумом", "Gradually increase focal length to tighten the shot from the original camera position."),
        CameraMove("slow_zoom_out", "Медленное отдаление зумом", "Gradually reduce focal length to widen the shot from the original camera position."),
        CameraMove("fast_zoom_in", "Быстрое приближение зумом", "Quickly increase focal length from a fixed position, then hold the tighter framing."),
        CameraMove("fast_zoom_out", "Быстрое отдаление зумом", "Quickly reduce focal length from a fixed position, then hold the wider framing."),
        CameraMove("crash_zoom_in", "Ударный зум на героя", "Snap the lens into a tight view of the subject, then hold on the point of interest."),
        CameraMove("crash_zoom_out", "Ударный зум от героя", "Snap the lens out to a wide view, then hold on the newly revealed context."),
    ),
    "Наезд и сопровождение": (
        CameraMove("dolly_in", "Плавный наезд", "Move the camera steadily toward the subject at a fixed focal length. Show natural depth parallax."),
        CameraMove("dolly_out", "Плавный отъезд", "Move the camera steadily away from the subject at a fixed focal length. Show natural depth parallax."),
        CameraMove("tracking", "Сопровождение героя", "Travel with the moving subject, matching their pace and maintaining a steady distance."),
        CameraMove("shoulder_follow", "Сопровождение из-за плеча", "Track behind the subject with their shoulder near the frame edge and their path visible ahead."),
        CameraMove("reverse_tracking", "Сопровождение спереди", "Glide backward in front of the advancing subject, matching their pace and keeping their face readable."),
        CameraMove("side_tracking", "Сопровождение сбоку", "Track parallel to the subject at their pace, retaining a clear side profile."),
        CameraMove("low_tracking", "Сопровождение у земли", "Track close to ground level along the subject's path and keep the movement visible."),
        CameraMove("vehicle_tracking", "Сопровождение транспорта", "Travel alongside the moving vehicle at matched speed, keeping it framed through passing layers."),
        CameraMove("chase", "Погоня за героем", "Follow fast behind the moving subject, adjusting the path as they turn and keeping them in sight."),
    ),
    "Сдвиг, дуга и облет": (
        CameraMove("truck_right", "Боковой сдвиг вправо", "Translate the camera to the right without pivoting. Keep the lens direction fixed."),
        CameraMove("truck_left", "Боковой сдвиг влево", "Translate the camera to the left without pivoting. Keep the lens direction fixed."),
        CameraMove("pedestal_up", "Вертикальный сдвиг вверх", "Raise the entire camera on a straight vertical path without tilting the lens."),
        CameraMove("pedestal_down", "Вертикальный сдвиг вниз", "Lower the entire camera on a straight vertical path without tilting the lens."),
        CameraMove("slider_right", "Короткий слайд вправо", "Slide a short distance to the right along a straight track to make near and far layers separate."),
        CameraMove("slider_left", "Короткий слайд влево", "Slide a short distance to the left along a straight track to make near and far layers separate."),
        CameraMove("pass_by", "Проезд мимо", "Glide forward past the subject, letting them pass to one side as the view opens beyond."),
        CameraMove("arc_right", "Дуга вправо", "Travel partway around the subject toward the right while keeping them in view."),
        CameraMove("arc_left", "Дуга влево", "Travel partway around the subject toward the left while keeping them in view."),
        CameraMove("orbit_cw", "Облет по часовой", "Orbit the subject clockwise on a circular path at consistent distance and height."),
        CameraMove("orbit_ccw", "Облет против часовой", "Orbit the subject counterclockwise on a circular path at consistent distance and height."),
    ),
    "Ручная и нательная камера": (
        CameraMove("handheld", "Ручная камера", "Use restrained handheld drift and small natural corrections while keeping the main action readable."),
        CameraMove("snorricam", "Камера на теле героя", "Keep a body-mounted camera facing the subject. Their face stays anchored as the background moves with each step."),
    ),
    "Кран, дрон и высота": (
        CameraMove("crane_up", "Подъем краном", "Rise on a smooth crane path from the opening view, tilting as needed to retain the subject."),
        CameraMove("crane_down", "Спуск краном", "Descend on a smooth crane path from the high opening view, keeping the subject visible."),
        CameraMove("drone_in", "Наезд с дрона", "Fly forward toward the point of interest on a stabilized aerial path with a steady horizon."),
        CameraMove("drone_out", "Отлет с дрона", "Fly backward on a stabilized aerial path to expand the view around the subject."),
        CameraMove("helicopter", "Панорамный пролет с высоты", "Sweep over the scene from a high aerial vantage, banking gently on a broad curved path."),
    ),
    "Особые приемы": (
        CameraMove("pov", "Камера глазами героя", "Use the hero's eye-level perspective and carry the camera with their gaze and body movement."),
        CameraMove("tilt_shift", "Эффект миниатюры", "Use a selective tilt-shift focus band on the action, softening the areas above and below it."),
        CameraMove("infinite_zoom", "Бесконечный зум", "Move continuously into the central detail and let each magnified layer lead seamlessly into the next."),
        CameraMove("earth_zoom", "От сцены до Земли", "Pull away from the location in one continuous acceleration, widening from local details to a view of Earth."),
        CameraMove("time_lapse", "Таймлапс", "Use a stable viewpoint and compress the passage of time so the scene changes rapidly in one continuous shot."),
        CameraMove("pass_through", "Проход сквозь объект", "Travel straight toward a foreground opening or surface, pass through it, and emerge into the space beyond in one shot."),
    ),
}

CAMERA_MOVES = {move.key: move for group in CAMERA_MOVE_GROUPS.values() for move in group}
CAMERA_MOVE_BUTTON = "Движение камеры"
