"""Video camera presets based on the movement index at https://aicameramovements.com/."""

from dataclasses import dataclass


CAMERA_CATALOG_URL = "https://aicameramovements.com/"


@dataclass(frozen=True)
class CameraMove:
    key: str
    label: str
    command: str
    example_id: str
    description_ru: str
    example_link: str = ""

    @property
    def example_url(self) -> str:
        return self.example_link or f"{CAMERA_CATALOG_URL}#shot-{self.example_id}"


CAMERA_MOVE_GROUPS = {
    "Панорама и наклон": (
        CameraMove(
            "static", "Неподвижная камера",
            "Lock the camera for the entire shot. Hold the original framing and focal length.",
            example_id="01", description_ru="Камера неподвижна на протяжении всего кадра.",
        ),
        CameraMove(
            "pan_right", "Панорама вправо",
            "Pivot smoothly to the right from a fixed position, keeping the horizon level.",
            example_id="02", description_ru="Камера поворачивается вправо с одной точки.",
        ),
        CameraMove(
            "pan_left", "Панорама влево",
            "Pivot smoothly to the left from a fixed position, keeping the horizon level.",
            example_id="02b", description_ru="Камера поворачивается влево с одной точки.",
        ),
        CameraMove(
            "whip_pan_right", "Резкая панорама вправо",
            "Whip-pan right with brief directional blur, then settle on a clear shot.",
            example_id="03", description_ru="Камера резко поворачивается вправо. Картинка на миг смазывается.",
        ),
        CameraMove(
            "whip_pan_left", "Резкая панорама влево",
            "Whip-pan left with brief directional blur, then settle on a clear shot.",
            example_id="03b", description_ru="Камера резко поворачивается влево. Картинка на миг смазывается.",
        ),
        CameraMove(
            "tilt_up", "Наклон вверх",
            "Tilt the lens upward on a fixed mount with no change in camera height.",
            example_id="04", description_ru="Камера с места поднимает взгляд, например от ног к лицу.",
        ),
        CameraMove(
            "tilt_down", "Наклон вниз",
            "Tilt the lens downward on a fixed mount with no change in camera height.",
            example_id="04b", description_ru="Камера с места опускает взгляд, например от лица к рукам.",
        ),
    ),
    "Зум и объектив": (
        CameraMove(
            "dolly_zoom", "Dolly zoom · фон приближается",
            "Dolly backward while zooming in at a matching rate. Keep the hero the same size and screen position as the background grows closer.",
            example_id="", description_ru="Камера отъезжает, объектив приближает. Герой сохраняет размер и положение, фон приближается.",
            example_link="https://www.adobe.com/creativecloud/video/production/cinematography/camera-shots-and-angles/dolly-zoom-shot.html",
        ),
        CameraMove(
            "slow_zoom_in", "Медленное приближение зумом",
            "Gradually increase focal length to tighten the shot from the original camera position.",
            example_id="05", description_ru="Камера стоит на месте. Объектив постепенно делает героя крупнее.",
        ),
        CameraMove(
            "slow_zoom_out", "Медленное отдаление зумом",
            "Gradually reduce focal length to widen the shot from the original camera position.",
            example_id="05b", description_ru="Объектив постепенно расширяет кадр, показывая больше окружения.",
        ),
        CameraMove(
            "fast_zoom_in", "Быстрое приближение зумом",
            "Quickly increase focal length from a fixed position, then hold the tighter framing.",
            example_id="06", description_ru="Объектив быстро укрупняет героя или деталь и удерживает крупный план.",
        ),
        CameraMove(
            "fast_zoom_out", "Быстрое отдаление зумом",
            "Quickly reduce focal length from a fixed position, then hold the wider framing.",
            example_id="06b", description_ru="Объектив быстро открывает более широкий план.",
        ),
        CameraMove(
            "crash_zoom_in", "Ударный зум на героя",
            "Snap the lens into a tight view of the subject, then hold on the point of interest.",
            example_id="07a", description_ru="Мгновенный скачок от общего плана к лицу или детали.",
        ),
        CameraMove(
            "crash_zoom_out", "Ударный зум от героя",
            "Snap the lens out to a wide view, then hold on the newly revealed context.",
            example_id="07b", description_ru="Мгновенный скачок от детали к общему плану.",
        ),
    ),
    "Наезд и сопровождение": (
        CameraMove(
            "dolly_in", "Плавный наезд",
            "Move the camera steadily toward the subject at a fixed focal length. Show natural depth parallax.",
            example_id="08", description_ru="Камера едет к герою, поэтому ближние предметы заметнее смещаются в кадре.",
        ),
        CameraMove(
            "dolly_out", "Плавный отъезд",
            "Move the camera steadily away from the subject at a fixed focal length. Show natural depth parallax.",
            example_id="09", description_ru="Камера отъезжает от героя и постепенно открывает окружение.",
        ),
        CameraMove(
            "tracking", "Сопровождение героя",
            "Travel with the moving subject, matching their pace and maintaining a steady distance.",
            example_id="16", description_ru="Камера движется в темпе героя и держит его в кадре.",
        ),
        CameraMove(
            "shoulder_follow", "Сопровождение из-за плеча",
            "Track behind the subject with their shoulder near the frame edge and their path visible ahead.",
            example_id="17", description_ru="Камера следует за героем. Его плечо у края кадра, дорога видна впереди.",
        ),
        CameraMove(
            "reverse_tracking", "Сопровождение спереди",
            "Glide backward in front of the advancing subject, matching their pace and keeping their face readable.",
            example_id="18", description_ru="Камера отъезжает перед идущим героем. Мы видим его лицо.",
        ),
        CameraMove(
            "side_tracking", "Сопровождение сбоку",
            "Track parallel to the subject at their pace, retaining a clear side profile.",
            example_id="19", description_ru="Камера движется рядом с героем и показывает его в профиль.",
        ),
        CameraMove(
            "low_tracking", "Сопровождение у земли",
            "Track close to ground level along the subject's path and keep the movement visible.",
            example_id="20", description_ru="Камера сопровождает героя у земли, чтобы показать шаги или колёса.",
        ),
        CameraMove(
            "vehicle_tracking", "Сопровождение транспорта",
            "Travel alongside the moving vehicle at matched speed, keeping it framed through passing layers.",
            example_id="21", description_ru="Камера едет рядом с транспортом и держит его в кадре.",
        ),
        CameraMove(
            "chase", "Погоня за героем",
            "Follow fast behind the moving subject, adjusting the path as they turn and keeping them in sight.",
            example_id="22", description_ru="Камера быстро следует за героем и подхватывает его повороты.",
        ),
    ),
    "Сдвиг, дуга и облет": (
        CameraMove(
            "truck_right", "Боковой сдвиг вправо",
            "Translate the camera to the right without pivoting. Keep the lens direction fixed.",
            example_id="10", description_ru="Камера едет вправо боком, сохраняя направление взгляда.",
        ),
        CameraMove(
            "truck_left", "Боковой сдвиг влево",
            "Translate the camera to the left without pivoting. Keep the lens direction fixed.",
            example_id="10b", description_ru="Камера едет влево боком, сохраняя направление взгляда.",
        ),
        CameraMove(
            "pedestal_up", "Вертикальный сдвиг вверх",
            "Raise the entire camera on a straight vertical path without tilting the lens.",
            example_id="11a", description_ru="Вся камера поднимается строго вертикально. Объектив смотрит прямо.",
        ),
        CameraMove(
            "pedestal_down", "Вертикальный сдвиг вниз",
            "Lower the entire camera on a straight vertical path without tilting the lens.",
            example_id="11b", description_ru="Вся камера опускается строго вертикально. Объектив смотрит прямо.",
        ),
        CameraMove(
            "slider_right", "Короткий слайд вправо",
            "Slide a short distance to the right along a straight track to make near and far layers separate.",
            example_id="12", description_ru="Камера чуть сдвигается вправо. Ближние детали смещаются заметнее фона.",
        ),
        CameraMove(
            "slider_left", "Короткий слайд влево",
            "Slide a short distance to the left along a straight track to make near and far layers separate.",
            example_id="12b", description_ru="Камера чуть сдвигается влево. Ближние детали смещаются заметнее фона.",
        ),
        CameraMove(
            "pass_by", "Проезд мимо",
            "Glide forward past the subject, letting them pass to one side as the view opens beyond.",
            example_id="13", description_ru="Камера проезжает мимо героя или предмета и открывает то, что за ним.",
        ),
        CameraMove(
            "arc_right", "Дуга вправо",
            "Travel partway around the subject toward the right while keeping them in view.",
            example_id="14", description_ru="Камера проходит часть круга вправо и показывает героя с другого ракурса.",
        ),
        CameraMove(
            "arc_left", "Дуга влево",
            "Travel partway around the subject toward the left while keeping them in view.",
            example_id="14b", description_ru="Камера проходит часть круга влево и показывает героя с другого ракурса.",
        ),
        CameraMove(
            "orbit_cw", "Облет по часовой",
            "Orbit the subject clockwise on a circular path at consistent distance and height.",
            example_id="15", description_ru="Камера огибает героя по часовой стрелке, сохраняя дистанцию.",
        ),
        CameraMove(
            "orbit_ccw", "Облет против часовой",
            "Orbit the subject counterclockwise on a circular path at consistent distance and height.",
            example_id="15b", description_ru="Камера огибает героя против часовой стрелки, сохраняя дистанцию.",
        ),
    ),
    "Ручная и нательная камера": (
        CameraMove(
            "stationary_handheld", "Лёгкое покачивание с места",
            "Keep the camera position, framing and focal length steady with only a tiny natural handheld sway. Keep faces, the horizon and any panel divider stable.",
            example_id="23", description_ru="Камера остаётся на месте и едва покачивается. Герой и главное действие остаются читаемыми.",
        ),
        CameraMove(
            "handheld", "Ручная камера",
            "Use restrained handheld drift and small natural corrections while keeping the main action readable.",
            example_id="23", description_ru="Кадр слегка покачивается, как при съёмке с рук.",
        ),
        CameraMove(
            "snorricam", "Камера на теле героя",
            "Keep a body-mounted camera facing the subject. Their face stays anchored as the background moves with each step.",
            example_id="24", description_ru="Камера закреплена на герое и смотрит на него. Лицо держится в кадре, фон раскачивается.",
        ),
    ),
    "Кран, дрон и высота": (
        CameraMove(
            "crane_up", "Подъем краном",
            "Rise on a smooth crane path from the opening view, tilting as needed to retain the subject.",
            example_id="25", description_ru="Камера плавно поднимается над сценой и открывает вид сверху.",
        ),
        CameraMove(
            "crane_down", "Спуск краном",
            "Descend on a smooth crane path from the high opening view, keeping the subject visible.",
            example_id="25b", description_ru="Камера плавно спускается с высоты к герою или месту действия.",
        ),
        CameraMove(
            "drone_in", "Наезд с дрона",
            "Fly forward toward the point of interest on a stabilized aerial path with a steady horizon.",
            example_id="26", description_ru="Камера летит вперёд и приближается к герою или месту с высоты.",
        ),
        CameraMove(
            "drone_out", "Отлет с дрона",
            "Fly backward on a stabilized aerial path to expand the view around the subject.",
            example_id="26b", description_ru="Камера отлетает назад с высоты, открывая больше пейзажа.",
        ),
        CameraMove(
            "helicopter", "Панорамный пролет с высоты",
            "Sweep over the scene from a high aerial vantage, banking gently on a broad curved path.",
            example_id="27", description_ru="Камера проходит над местностью по широкой дуге.",
        ),
    ),
    "Особые приемы": (
        CameraMove(
            "pov", "Камера глазами героя",
            "Use the hero's eye-level perspective and carry the camera with their gaze and body movement.",
            example_id="s1", description_ru="Зритель видит сцену глазами героя. В кадре могут быть его руки.",
        ),
        CameraMove(
            "tilt_shift", "Эффект миниатюры",
            "Use a selective tilt-shift focus band on the action, softening the areas above and below it.",
            example_id="s2", description_ru="Узкая полоса в фокусе и мягкие края делают сцену похожей на миниатюру.",
        ),
        CameraMove(
            "infinite_zoom", "Бесконечный зум",
            "Move continuously into the central detail and let each magnified layer lead seamlessly into the next.",
            example_id="s3", description_ru="Камера всё глубже приближает одну деталь, и в ней открываются новые планы.",
        ),
        CameraMove(
            "earth_zoom", "От сцены до Земли",
            "Pull away from the location in one continuous acceleration, widening from local details to a view of Earth.",
            example_id="s4", description_ru="Кадр отдаляется от героя или места до вида всей планеты.",
        ),
        CameraMove(
            "time_lapse", "Таймлапс",
            "Use a stable viewpoint and compress the passage of time so the scene changes rapidly in one continuous shot.",
            example_id="s5", description_ru="В одном ракурсе время заметно ускоряется, например день сменяется ночью.",
        ),
        CameraMove(
            "pass_through", "Проход сквозь объект",
            "Travel straight toward a foreground opening or surface, pass through it, and emerge into the space beyond in one shot.",
            example_id="s6", description_ru="Камера проходит через проём или поверхность в пространство за ними.",
        ),
    ),
}

CAMERA_MOVES = {move.key: move for group in CAMERA_MOVE_GROUPS.values() for move in group}
CAMERA_MOVE_BUTTON = "Движение камеры"
