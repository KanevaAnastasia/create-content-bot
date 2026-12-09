import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import inner_boss_workflow as workflow
from app.inner_boss_scenes import (
    PILOT_SCRIPT, clock_overlays, day_overlay, dialogue_caption_cues, effect_events, frame_actions, parse_script, render_master,
    render_scene, title_overlays,
)
from app.session_store import _chat_session_cache_payload
from app.story_visual_text import VIDEO_NO_TEXT_RULE


def test_pilot_and_inline_format_preserve_speakers_and_silent_titles():
    scenes = parse_script(PILOT_SCRIPT)
    assert len(scenes) == 12
    assert sum(scene["duration"] for scene in scenes) == 90
    assert [line["text"] for scene in scenes[5:] for line in scene["turns"] if line["speaker"] == "hero"] == ["Слышу"]
    assert scenes[10]["turns"] == [] and len(scenes[10]["titles"]["ru"]) == 2
    assert effect_events(scenes[2], 7, 0).count(("alarm", 2.3, 1.0)) == 1
    inline, = parse_script(
        'Сцена 1. Утро\nЗвонит будильник. **Босс:** «Ещё пять минут». '
        'Герой: "Ладно". Герой засыпает.\nЗвук: гром@1.2'
    )
    assert [turn["text"] for turn in inline["turns"]] == ["Ещё пять минут", "Ладно"]
    assert effect_events(inline, 7, 1) == [("thunder", 1.2, 1.6)]
    assert "Герой засыпает" in inline["visual"] and "Ладно" not in inline["visual"]


def test_montage_only_correction_keeps_approved_paid_assets():
    session = {}
    workflow.initialize(session, PILOT_SCRIPT)
    data = session[workflow.KEY]
    old = data["scenes"][0]
    old.update(image="approved.png", video="approved.mp4", video_duration=8, approved=True,
               audio={"ru": {"duration": 4.0}})
    next_scene = data["scenes"][1]
    workflow._replace_scene(data, old["body"].replace("щелчок, шорох", "щелчок@6, шорох"))
    revised = data["scenes"][0]
    assert revised["image"] == old["image"] and revised["video"] == old["video"]
    assert revised["audio"] == old["audio"] and "approved" not in revised
    assert revised["fx_times"]["click"] == [6]
    assert data["scenes"][1] is next_scene
    assert _chat_session_cache_payload(session)[workflow.KEY]["scenes"][0]["video"] == old["video"]


def test_written_answer_uses_a_final_keyframe_and_keeps_the_exact_text(monkeypatch, tmp_path):
    script = (
        'Сцена 1. Ответ · 4 секунды\nГерой печатает на ноутбуке.\n'
        'Движение камеры: dolly_in\nНадпись в конце: On the laptop screen show "Try again tomorrow"'
    )
    scene, = parse_script(script)
    opening = tmp_path / 'opening.png'
    opening.write_bytes(b'opening')
    scene['image'] = str(opening)
    video = AsyncMock(return_value=b'video')
    prompts = []

    def generate(prompt, **kwargs):
        prompts.append(prompt)
        return b'ending'

    monkeypatch.setattr('app.vertex_images.generate_image_vertex', generate)
    monkeypatch.setattr(workflow, '_target', lambda data, suffix: tmp_path / ('scene' + suffix))
    monkeypatch.setattr('app.handlers.handlers_media_core._generate_video_bytes_with_high_load_retry', video)

    assert workflow._needs_boss_frame(scene)
    asyncio.run(workflow._boss_image({}, scene))
    assert 'Exact visible lettering: On the laptop screen show "Try again tomorrow".' in prompts[0]
    assert 'Плавный наезд' in prompts[0]
    assert 'Match the original camera' not in prompts[0]
    prompt = workflow._video_prompt_for_review(scene)
    asyncio.run(workflow._video(None, {}, scene, approved_prompt=prompt))
    sent = video.await_args.kwargs
    assert sent['end_image'] == b'ending' and sent['kling_keyframes'] is True
    assert 'Try again tomorrow' not in sent['prompt'] and 'Exact visible lettering:' not in sent['prompt']
    assert 'On-screen text policy:' in sent['prompt']


def test_inner_boss_camera_reveal_requests_a_new_final_composition(monkeypatch, tmp_path):
    endpoint = "Средний план. Видны герой и открытая дверь."
    scene, = parse_script(
        "Сцена 1. Дверь · 4 секунды\nРука героя нажимает ручку, дверь открывается.\n"
        f"Движение камеры: crane_up\nКонечный ракурс: {endpoint}"
    )
    opening = tmp_path / "opening.png"
    opening.write_bytes(b"opening")
    scene["image"] = str(opening)
    prompts = []

    def generate(prompt, **kwargs):
        prompts.append(prompt)
        return b"ending"

    monkeypatch.setattr("app.vertex_images.generate_image_vertex", generate)
    monkeypatch.setattr(workflow, "_target", lambda data, suffix: tmp_path / ("scene" + suffix))
    assert workflow._needs_boss_frame(scene)
    asyncio.run(workflow._boss_image({}, scene))
    assert endpoint in prompts[0] and "Match the original camera" not in prompts[0]
    assert "Camera endpoint: " + endpoint in workflow._video_prompt_for_review(scene)


def test_scene_five_title_is_bilingual_and_hero_stays_silent():
    scene = parse_script(PILOT_SCRIPT)[4]
    assert scene["turns"] == [{"speaker": "boss", "text": "Ты просто ленивый!"}]
    assert "Only Boss speaks." in workflow._video_dialogue_direction(scene)
    assert "повторяешь" not in " ".join(frame_actions(scene))
    ru = title_overlays(scene, 9, "ru")
    en = title_overlays(scene, 9, "en")
    assert [cue["text"] for cue in ru] == ["Лень это не то, кто ты.", "Это то, что ты повторяешь"]
    assert [cue["text"] for cue in en] == ["Laziness isn’t who you are.", "It’s what you keep doing."]
    assert "yellow_script" not in ru[0] and [cue["shake"] for cue in ru] == [False, True]
    assert ru[0]["start_sec"] == en[0]["start_sec"] == 3 and ru[0]["anchor_ratio"] == pytest.approx(0.28)


def test_moving_title_during_edit_reuses_picture_and_audio(monkeypatch):
    session = {}
    workflow.initialize(session, PILOT_SCRIPT)
    data = session[workflow.KEY]
    data.update(index=4, stage="edit", masters={"ru": "old.mp4"})
    scene = data["scenes"][4]
    scene.update(video="original.mp4", image="original.png", audio={"ru": {"duration": 1}}, approved=True)
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_show", AsyncMock())
    edit = AsyncMock()
    monkeypatch.setattr(workflow, "_edit", edit)
    assert asyncio.run(workflow._handle_title_position(None, session, "Позиция титра: 4,25 48 12"))
    revised = data["scenes"][4]
    edit.assert_awaited_once_with(data, revised)
    assert data["stage"] == "edit" and "masters" not in data and "approved" not in revised
    assert all(revised[key] == scene[key] for key in ("video", "image", "audio", "turns"))
    ru = title_overlays(revised, 9, "ru")[0]
    assert ru["start_sec"] == 4.25 and ru["anchor_x_ratio"] == 0.48 and ru["anchor_ratio"] == 0.12


def test_scene_workflow_advances_only_after_preview_approval(monkeypatch):
    script = 'Сцена 1. Утро\nГерой открывает глаза.\n\nСцена 2. День\nГерой идёт.'
    session = {"story_english_requested": False}
    workflow.initialize(session, script)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_show", AsyncMock())

    async def image(data, scene):
        scene["image"] = "generated.png"
        scene["frame_policy"] = workflow.FRAME_POLICY

    async def video(update, data, scene, *, approved_prompt):
        assert approved_prompt
        scene["video"] = "generated.mp4"

    async def edit(data, scene):
        scene["previews"] = {"ru": "edited.mp4"}

    monkeypatch.setattr(workflow, "_image", AsyncMock(side_effect=image))
    monkeypatch.setattr(workflow, "_video", AsyncMock(side_effect=video))
    monkeypatch.setattr(workflow, "_edit", AsyncMock(side_effect=edit))
    for stage in ("scene", "image", "video_prompt", "video", "edit"):
        asyncio.run(workflow.handle_text(update, session, "OK"))
        assert session[workflow.KEY]["stage"] == stage
        assert session[workflow.KEY]["index"] == 0
    asyncio.run(workflow.handle_text(update, session, "OK"))
    assert session[workflow.KEY]["index"] == 1
    assert session[workflow.KEY]["scenes"][0]["approved"]
    assert workflow._image.await_count == workflow._video.await_count == workflow._edit.await_count == 1


def test_scene_edit_button_works_from_translation_without_approving_audio(monkeypatch):
    session = {}
    workflow.initialize(session, PILOT_SCRIPT)
    data = session[workflow.KEY]
    data.update(index=7, stage="translation")
    scene = data["scenes"][7]
    scene["en_turns"] = ["Hear that? Rain again.", "I hear it."]
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    audio = AsyncMock()
    monkeypatch.setattr(workflow, "_audio", audio)
    assert any(row[0].text == workflow.SCENE_EDIT_BUTTON for row in workflow.keyboard(session).keyboard)

    asyncio.run(workflow.handle_text(update, session, workflow.SCENE_EDIT_BUTTON))
    asyncio.run(workflow.handle_text(update, session, "ОК"))
    assert data["stage"] == "translation" and data["scenes"][7] is scene
    asyncio.run(workflow.handle_text(update, session, "Отмена"))
    assert "scene_edit_index" not in data and data["stage"] == "translation"

    asyncio.run(workflow.handle_text(update, session, workflow.SCENE_EDIT_BUTTON))
    asyncio.run(workflow.handle_text(update, session, "Сцена 8. День 48 · 6 секунд\nГерой открывает окно."))
    assert data["stage"] == "scene" and data["index"] == 7 and "scene_edit_index" not in data
    assert data["scenes"][7]["visual"] == "Герой открывает окно."
    assert data["scenes"][7]["turns"] == [] and "en_turns" not in data["scenes"][7]
    audio.assert_not_awaited()


def test_previous_step_restores_last_frame_and_reuses_video(tmp_path, monkeypatch):
    session = {}
    workflow.initialize(session, PILOT_SCRIPT)
    data = session[workflow.KEY]
    data.update(index=9, stage="video")
    scene = data["scenes"][9]
    for name in ("image", "boss_image", "video"):
        file = tmp_path / name
        file.write_bytes(b"saved")
        scene[name] = str(file)
    scene["frame_policy"] = workflow.FRAME_POLICY
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_show", AsyncMock())
    paid = AsyncMock()
    for name in ("_image", "_boss_image", "_video"):
        monkeypatch.setattr(workflow, name, paid)
    assert any(row[0].text == workflow.PREVIOUS_STEP_BUTTON for row in workflow.keyboard(session).keyboard)

    asyncio.run(workflow.handle_text(update, session, workflow.PREVIOUS_STEP_BUTTON))
    assert data["stage"] == "video_prompt" and data["video_prompt_review"]["reuse_video"]
    asyncio.run(workflow.handle_text(update, session, "ОК"))
    assert data["stage"] == "video"

    asyncio.run(workflow.handle_text(update, session, workflow.PREVIOUS_STEP_BUTTON))
    asyncio.run(workflow.handle_text(update, session, workflow.PREVIOUS_STEP_BUTTON))
    assert data["stage"] == "boss_image" and data["index"] == 9
    assert scene["boss_image"] == str(tmp_path / "boss_image")
    assert "video_prompt_review" not in data
    asyncio.run(workflow.handle_text(update, session, workflow.PREVIOUS_STEP_BUTTON))
    assert data["stage"] == "image" and scene["video"] == str(tmp_path / "video")
    paid.assert_not_awaited()


def test_manual_frame_setup_for_future_scene_and_independent_prompt_edits(tmp_path, monkeypatch):
    from io import BytesIO

    from PIL import Image
    from app.handlers import handlers_media_core

    session = {}
    workflow.initialize(session, PILOT_SCRIPT)
    data = session[workflow.KEY]
    data.update(index=7, stage="translation", scene_edit_index=7)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock(), reply_photo=AsyncMock()))
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_target", lambda run, suffix: tmp_path / f'{run["index"] + 1}{suffix}')
    generate = AsyncMock()
    monkeypatch.setattr(workflow, "_image", generate)
    monkeypatch.setattr(workflow, "_boss_image", generate)
    frame = BytesIO()
    Image.new("RGB", (180, 320), "#142141").save(frame, "JPEG")
    for choice in ("Кадры сцены 9", "Загрузить последний кадр"):
        asyncio.run(workflow.handle_text(update, session, choice))
    asyncio.run(workflow.handle_frame_upload(update, session, frame.getvalue()))
    asyncio.run(workflow.handle_text(update, session, "Загрузить первый кадр"))
    asyncio.run(workflow.handle_frame_upload(update, session, frame.getvalue()))
    scene = data["scenes"][8]
    old_start = scene["image"]
    assert Path(old_start).name == "9-uploaded-image.png" and Path(scene["boss_image"]).exists()
    assert scene["end_frame_mode"] == "upload" and workflow._needs_boss_frame(scene)
    for choice in ("Промпт первого кадра", "Крупный кадр, герой у фонаря.", "Готово"):
        asyncio.run(workflow.handle_text(update, session, choice))
    assert scene["frame_prompt_overrides"]["image"] == "Крупный кадр, герой у фонаря."
    assert scene["image"] == old_start and "frame_setup" not in data
    assert (data["index"], data["stage"], data["scene_edit_index"]) == (7, "translation", 7)
    generate.assert_not_awaited()
    kling = AsyncMock(return_value=b"video")
    monkeypatch.setattr(handlers_media_core, "_generate_video_bytes_with_high_load_retry", kling)
    stable = dict(data, index=8)
    asyncio.run(workflow._video(update, stable, scene))
    pair = kling.await_args.kwargs
    assert pair["kling_keyframes"] and pair["end_image"] == Path(scene["boss_image"]).read_bytes()
    asyncio.run(workflow._video(update, stable, dict(scene, end_frame_mode="none")))
    single = kling.await_args.kwargs
    assert single["end_image"] is None and "kling_keyframes" not in single


def test_inner_boss_camera_stop_can_use_only_the_starting_still():
    scene = parse_script(
        "Сцена 1. У стола · 5 секунд\n"
        "Герой выравнивает раскрытую книгу.\n"
        "Движение камеры: dolly_in\n"
        "Конечный ракурс: Руки и книга остаются в центре.\n"
        "Последний кадр: не нужен"
    )[0]
    assert scene["end_frame_mode"] == "none"
    prompt = workflow._video_prompt_for_review(scene)
    assert "Руки и книга остаются в центре." in prompt
    assert "ending keyframe" not in prompt.lower()


def test_script_can_set_last_frame_requirement_independently_of_cast():
    source = "Сцена 1\nГерой открывает глаза. Появляется Босс.\nПоследний кадр: не нужен"
    single, = parse_script(source)
    pair, = parse_script(source.replace("не нужен", "создать").replace(" Появляется Босс.", ""))
    assert not workflow._needs_boss_frame(single) and workflow._needs_boss_frame(pair)
    assert "Последний кадр" not in " ".join(frame_actions(single) + frame_actions(pair))


def test_inner_boss_art_direction_reaches_opening_ending_and_frame_edits(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from app import vertex_images

    scene, = parse_script("Сцена 1\nГерой добегает до гребня. Вдали рассвет.")
    scene["end_frame_mode"] = "generate"
    generate = Mock(return_value=b"frame")
    monkeypatch.setattr(vertex_images, "generate_image_vertex", generate)
    monkeypatch.setattr(workflow, "_target", lambda _, suffix: tmp_path / f"frame{suffix}")
    data = {"index": 0}

    asyncio.run(workflow._image(data, scene))
    asyncio.run(workflow._boss_image(data, scene))
    asyncio.run(workflow._revise_frame(data, scene, "boss_image", "Покажи героя со спины на рассвете."))

    opening, ending, edit = (call.args[0] for call in generate.call_args_list)
    for prompt in (opening, ending, edit):
        assert prompt.startswith(workflow.FRAME_ART_DIRECTION)
        assert "side-on camera" in prompt and "Follow any explicit camera" in prompt
        assert "flat geometric 2D" in prompt and "soft lighting accents" in prompt
    assert "Reference 1 fixes character identity only" in opening
    assert "Depict the initial pose" in opening and "Depict the final visible beat only" in ending
    assert "Покажи героя со спины на рассвете." in edit


def test_silent_scene_and_music_render_real_video(tmp_path):
    import subprocess
    import wave
    from array import array

    from app.post_production import _has_audio_stream, _media_duration, _resolve_ffmpeg

    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        pytest.skip("ffmpeg is unavailable")
    raw = tmp_path / "raw.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=blue:s=180x320:d=3:r=30",
                    "-c:v", "libx264", str(raw)], check=True)
    scene, = parse_script("Сцена 1. Утро · 3 секунды\nГерой открывает глаза.\nЗвук: гром, щелчок@1.5\nТитр: Я уже встал.")
    scene["video"] = str(raw)
    edited = tmp_path / "edit.mp4"
    clicks = render_scene(scene, edited, language="ru", duration=3, defer_clicks=True)
    assert clicks == [("click", 1.5, 0.07)]
    assert _has_audio_stream(edited)
    assert _media_duration(edited) == pytest.approx(3, abs=0.08)
    assert "Я уже встал." in edited.with_suffix(".ass").read_text()
    music = tmp_path / "music.wav"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(music)], check=True)
    output = tmp_path / "master.mp4"
    render_master([edited, edited, edited], music, output, loop_music=True,
                  scene_clicks=[clicks, [("click", 1.64, 0.07)], []],
                  rhythmic_clicks_from_scene=2)
    assert _has_audio_stream(output)
    assert _media_duration(output) == pytest.approx(9, abs=0.15)
    with wave.open(str(tmp_path / "master-clicks.wav"), "rb") as stem:
        rate = stem.getframerate()
        channels = stem.getnchannels()
        samples = array("h", stem.readframes(stem.getnframes()))
    for click_time in (1.5, _media_duration(edited) + 1.64):
        onset = round(click_time * rate) * channels
        window = round(0.05 * rate) * channels
        assert not any(samples[onset - window:onset])
        assert any(samples[onset:onset + round(0.02 * rate) * channels])
    start = _media_duration(edited)
    assert not any(samples[round((start - 0.1) * rate) * channels:round(start * rate) * channels])
    for beat in range(25):
        tick = start + beat * 0.24
        offset = round(tick * rate) * channels
        transient = samples[offset:offset + round(0.02 * rate) * channels]
        assert max(map(abs, transient)) > 4500



def test_opening_title_can_skip_spoken_word_without_showing_duplicate_caption(tmp_path, monkeypatch):
    from app import inner_boss_mix, post_production

    sentence = "Давай еще пять минуточек"
    scene, = parse_script(f"Сцена 1. Утро\nБосс наклоняется.\nБосс: «{sentence}».")
    scene.update(video=str(tmp_path / "raw.mp4"), speech_start_sec=1)
    scene["audio"] = {"ru": {
        "path": str(tmp_path / "voice.wav"),
        "duration": len(sentence) / 20,
        "alignment": {
            "characters": list(sentence),
            "character_start_times_seconds": [i / 20 for i in range(len(sentence))],
            "character_end_times_seconds": [(i + 1) / 20 for i in range(len(sentence))],
        },
    }}
    written = {}
    monkeypatch.setattr(inner_boss_mix, "score", lambda *args, **kwargs: None)
    monkeypatch.setattr(post_production, "_media_duration", lambda *args: 3)
    monkeypatch.setattr(post_production, "_video_dimensions", lambda *args: (720, 1280))
    monkeypatch.setattr(post_production, "_run_ffmpeg", lambda *args, **kwargs: None)

    def capture(path, captions, **kwargs):
        written.update(captions=captions, **kwargs)

    monkeypatch.setattr(post_production, "_write_burned_subtitle_ass", capture)
    render_scene(scene, tmp_path / "edit.mp4", language="ru", duration=3,
                 opening_title_style={"editorial_style_id": "2", "skip_spoken_words": 1})

    title, = written["title_cues"]
    assert title["text"] == "Еще пять минуточек"
    assert title["start_sec"] == pytest.approx(1.3)
    assert [word["text"] for word in title["word_timing"]] == ["Еще", "пять", "минуточек"]
    assert written["captions"] == []


def test_appearance_anchors_exclude_dialogue_and_clock_digits():
    scene = parse_script(PILOT_SCRIPT)[0]
    opening, appearance = frame_actions(scene)
    assert "спит с закрытыми глазами" in opening
    assert "приоткрывает глаза" in appearance
    assert "Босс" not in opening and "появляется Босс" in appearance
    assert "минуточек" not in opening + appearance
    assert "06:00" not in opening + appearance and "09:00" not in opening + appearance
    assert clock_overlays(scene, 8) == []
    scene["clock_position"] = [0.091, 0.772]
    on_clock = clock_overlays(scene, 8)
    assert [cue["text"] for cue in on_clock] == ["06:00", "09:00"]
    assert [cue["start_sec"] for cue in on_clock] == [0, 6.85]
    assert on_clock[0]["end_sec"] == on_clock[1]["start_sec"]
    assert all(cue["clock_display"] and cue["anchor_x_ratio"] == 0.091 for cue in on_clock)


def test_day_card_uses_explicit_header_or_first_line():
    scenes = parse_script(PILOT_SCRIPT)
    assert day_overlay(scenes[0], 8, "en")[0]["text"] == "Day 1"
    assert day_overlay(scenes[1], 7, "ru")[0]["text"] == "День 2"
    assert day_overlay(scenes[2], 7, "ru")[0]["text"] == "День 3-345"
    assert day_overlay(scenes[2], 7, "en")[0]["text"] == "Day 3-345"
    panels = dict(scenes[2], panel_days=[5, 15, 67, 156, 345])
    labels = day_overlay(panels, 7, "en")
    assert [label["text"] for label in labels] == ["Day 5", "Day 15", "Day 67", "Day 156", "Day 345"]
    assert [label["anchor_ratio"] for label in labels] == pytest.approx([0.013, 0.213, 0.413, 0.613, 0.813])
    assert all(label["start_sec"] == 0 and label["end_sec"] == 7 for label in labels)
    assert day_overlay(scenes[3], 8, "ru") == []
    scene, = parse_script("Сцена 1. Утро\nДень 12. Герой встаёт с кровати.")
    cue, = day_overlay(scene, 7, "ru")
    assert cue["text"] == "День 12" and cue["anchor_top_left"]
    assert cue["start_sec"] == 0 and cue["end_sec"] == 7
    assert frame_actions(scene) == ("Герой встаёт с кровати.", "")


def test_appearance_frame_requires_its_own_approval(monkeypatch):
    session = {"story_english_requested": False}
    workflow.initialize(session, "Сцена 1. Утро\nГерой открывает глаза. На стене появляется Босс.")
    data = session[workflow.KEY]
    data["stage"], data["languages"] = "image", ["ru"]
    scene = data["scenes"][0]
    scene.update(image="before.png", frame_policy=workflow.FRAME_POLICY)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_show", AsyncMock())

    async def make_appearance(data, scene):
        scene["boss_image"] = "after.png"

    monkeypatch.setattr(workflow, "_boss_image", AsyncMock(side_effect=make_appearance))
    monkeypatch.setattr(workflow, "_video", AsyncMock())
    asyncio.run(workflow.handle_text(update, session, "OK"))
    assert data["stage"] == "boss_image"
    workflow._video.assert_not_called()
    asyncio.run(workflow.handle_text(update, session, "OK"))
    assert data["stage"] == "video_prompt"
    workflow._video.assert_not_called()
    asyncio.run(workflow.handle_text(update, session, "OK"))
    assert data["stage"] == "video"
    workflow._video.assert_awaited_once()


@pytest.mark.parametrize("use_segments", [False, True])
def test_caption_turns_split_even_when_provider_joins_the_text(use_segments):
    lines = ["Just five more minutes.", "Okay, five minutes won't make a difference."]
    text = "".join(lines)
    scene = {"en_turns": lines}
    audio = {"alignment": {
        "characters": list(text),
        "character_start_times_seconds": [i / 10 for i in range(len(text))],
        "character_end_times_seconds": [(i + 1) / 10 for i in range(len(text))],
    }}
    if use_segments:
        audio["turn_starts"] = [0, len(lines[0])]
    cues = dialogue_caption_cues(scene, audio, language="en", lead=1, duration=9)
    boundary = 1 + len(lines[0]) / 10
    assert all(cue["end_sec"] <= boundary for cue in cues if cue["start_sec"] < boundary)
    rendered_words = {word for cue in cues for word in cue["fixed_block_words"]}
    assert {"minutes.", "Okay,"} <= rendered_words
    assert not any("minutes.Okay," in cue["fixed_block_words"] for cue in cues)


@pytest.mark.parametrize("stage", ["image", "boss_image"])
def test_image_feedback_edits_only_selected_frame_and_waits_for_approval(tmp_path, monkeypatch, stage):
    from app import vertex_images

    session = {}
    workflow.initialize(session, PILOT_SCRIPT)
    data = session[workflow.KEY]
    data["stage"] = stage
    scene = data["scenes"][0]
    for key in ("image", "boss_image"):
        path = tmp_path / f"{key}.png"
        path.write_bytes(key.encode())
        scene[key] = str(path)
    scene["audio"] = {"ru": {"path": "voice.mp3"}}
    scene["video"] = "old.mp4"
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_show", AsyncMock())
    monkeypatch.setattr(workflow, "_target", lambda _data, suffix: tmp_path / f"new{suffix}")
    script_rewrite = AsyncMock()
    monkeypatch.setattr(workflow, "revise_scene", script_rewrite)
    image_requests = []

    def generate(prompt, *, reference_images, aspect_ratio):
        image_requests.append((prompt, reference_images[0], aspect_ratio))
        return b"updated image"

    monkeypatch.setattr(vertex_images, "generate_image_vertex", generate)
    original_opening = scene["image"]
    asyncio.run(workflow.handle_text(update, session, "ИЗМЕНИТЬ"))
    asyncio.run(workflow.handle_text(update, session, "ОК"))
    assert not image_requests
    asyncio.run(workflow.handle_text(update, session, "Герой спит с закрытыми глазами"))
    prompt, reference, ratio = image_requests[0]
    assert "Герой спит с закрытыми глазами" in prompt
    assert reference == stage.encode() and ratio == "9:16"
    assert data["stage"] == stage and not data.get("scene_image_edit_pending")
    assert scene["audio"]["ru"]["path"] == "voice.mp3" and "video" not in scene
    script_rewrite.assert_not_called()
    if stage == "image":
        assert "boss_image" not in scene
    else:
        assert scene["image"] == original_opening


def test_frame_prompt_feedback_regenerates_without_editing_the_script(monkeypatch):
    from app import llm_utils

    session = {}
    workflow.initialize(session, PILOT_SCRIPT)
    data = session[workflow.KEY]
    data["stage"] = "image"
    original = data["scenes"][0]
    original["image"] = "old.png"
    original["audio"] = {"ru": {"path": "voice.mp3"}}
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_show", AsyncMock())
    monkeypatch.setattr(llm_utils, "gemini_generate_sync", lambda *_, **__: "Крупнее лицо спящего героя.")
    monkeypatch.setattr(workflow, "_revise_frame", AsyncMock())

    async def create(_data, scene):
        assert "Крупнее лицо" in scene["frame_prompt_overrides"]["image"]
        scene["image"] = "new.png"

    monkeypatch.setattr(workflow, "_image", AsyncMock(side_effect=create))
    asyncio.run(workflow.handle_text(update, session, "ФИДБЕК"))
    workflow._image.assert_not_awaited()
    asyncio.run(workflow.handle_text(update, session, "Крупнее лицо"))
    assert data["stage"] == "image"
    revised = data["scenes"][0]
    assert revised["body"] == original["body"] and revised["audio"] == original["audio"]
    assert revised["image"] == "new.png"
    workflow._revise_frame.assert_not_awaited()


def test_speech_timing_can_be_changed_repeatedly_without_generating_media(monkeypatch):
    session = {}
    workflow.initialize(session, PILOT_SCRIPT)
    data = session[workflow.KEY]
    data["stage"] = "edit"
    scene = data["scenes"][0]
    scene.update(video="raw.mp4", video_duration=8, audio={"ru": {"path": "voice.mp3"}})
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_show", AsyncMock())
    monkeypatch.setattr(workflow, "_edit", AsyncMock())
    monkeypatch.setattr(workflow, "_video", AsyncMock())
    monkeypatch.setattr(workflow, "_audio", AsyncMock())
    asyncio.run(workflow.handle_text(update, session, "Сдвинуть озвучку"))
    asyncio.run(workflow.handle_text(update, session, "ОК"))
    workflow._edit.assert_not_awaited()
    asyncio.run(workflow.handle_text(update, session, "00:04,4"))
    asyncio.run(workflow.handle_text(update, session, "Озвучка:3.2"))
    assert [call.args[1]["speech_start_sec"] for call in workflow._edit.await_args_list] == [4.4, 3.2]
    assert data["stage"] == "edit"
    assert data["scenes"][0]["video"] == "raw.mp4" and data["scenes"][0]["audio"] == scene["audio"]
    workflow._video.assert_not_awaited()
    workflow._audio.assert_not_awaited()


def test_boss_passes_both_images_and_preserves_alarm_cues(tmp_path, monkeypatch):
    from app.handlers import handlers_media_core

    run = AsyncMock(return_value=b"video")
    monkeypatch.setattr(handlers_media_core, "_generate_video_bytes_with_high_load_retry", run)
    monkeypatch.setattr(workflow, "_target", lambda _, suffix: tmp_path / f"render{suffix}")
    paths = [tmp_path / name for name in ("before.png", "after.png")]
    for index, path in enumerate(paths):
        path.write_bytes(bytes([index + 1]))
    pair, _, montage = parse_script(PILOT_SCRIPT)[:3]
    pair.update(image=str(paths[0]), boss_image=str(paths[1]))
    montage.update(image=str(paths[0]), end_image=str(paths[1]))
    for scene in (pair, montage):
        asyncio.run(workflow._video(None, {}, scene))

    first, second = [call.kwargs for call in run.await_args_list]
    assert first["start_image"] == b"\x01" and first["end_image"] == b"\x02"
    assert first["kling_keyframes"] is True and first["audio_enabled"] is False
    assert first["duration_sec"] == 8 and "Keyframes" not in first["prompt"]
    assert "When Boss speaks, animate the shadow's mouth while Hero listens with his lips closed." in first["prompt"]
    assert "When Hero speaks, animate Hero's mouth while Boss stays quiet" in first["prompt"]
    assert first["prompt"].index("1. Boss, the red-edged shadow speaks:") < first["prompt"].index("2. Hero, the human character speaks:")
    assert second["end_image"] is None and "kling_keyframes" not in second
    assert "image-to-video" not in second["prompt"] and "No audio" not in second["prompt"]
    assert "At 0s: the alarm clock visibly vibrates" in second["prompt"]
    assert "At 2.3s: the alarm clock visibly vibrates" in second["prompt"]
    assert "At 0.75s: the Hero presses the clock button" in second["prompt"]


def test_continuation_button_keeps_exact_last_frame_and_uses_single_image(tmp_path, monkeypatch):
    from app import video_frame_extraction
    from app.handlers import handlers_media_core

    session = {}
    workflow.initialize(session, PILOT_SCRIPT)
    data = session[workflow.KEY]
    data.update(stage="image", index=4)
    previous, scene = data["scenes"][3:5]
    previous_video = tmp_path / "previous.mp4"
    previous_video.write_bytes(b"previous")
    previous.update(approved=True, video=str(previous_video))
    scene.update(image="old-start.png", boss_image="old-end.png", audio={"ru": {"duration": 1}})
    # Even an explicit character entrance must not make a second reference in this mode.
    scene["visual"] = "Герой держит коробку. В зеркале появляется Босс."
    extract = AsyncMock()
    monkeypatch.setattr(video_frame_extraction, "extract_last_video_frame", lambda **_: b"exact frame")
    monkeypatch.setattr(workflow, "_target", lambda _, suffix: tmp_path / f"target{suffix}")
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_show", AsyncMock())
    monkeypatch.setattr(workflow, "_boss_image", extract)
    generate = AsyncMock(return_value=b"video")
    monkeypatch.setattr(handlers_media_core, "_generate_video_bytes_with_high_load_retry", generate)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    assert any(row[0].text == workflow.CONTINUE_PREVIOUS for row in workflow.keyboard(session).keyboard)
    asyncio.run(workflow.handle_text(update, session, workflow.CONTINUE_PREVIOUS))
    assert data["stage"] == "image"
    assert scene["continuation_source"] == str(previous_video)
    assert scene["audio"] and "boss_image" not in scene
    assert Path(scene["image"]).read_bytes() == b"exact frame"
    assert workflow.CONTINUITY_DIRECTIVE in scene["body"]
    generate.assert_not_awaited()
    asyncio.run(workflow.handle_text(update, session, "ОК"))
    assert data["stage"] == "video_prompt"
    extract.assert_not_awaited()
    generate.assert_not_awaited()
    asyncio.run(workflow.handle_text(update, session, "ОК"))
    request = generate.await_args.kwargs
    assert request["start_image"] == b"exact frame" and request["end_image"] is None
    assert "kling_keyframes" not in request
    assert "Continue directly" not in request["prompt"] and "overlay text" not in request["prompt"]


def test_motion_feedback_after_video_keeps_scene_and_approved_start_frame(monkeypatch):
    session = {}
    workflow.initialize(session, PILOT_SCRIPT)
    data = session[workflow.KEY]
    data.update(index=6, stage="video")
    scene = data["scenes"][6]
    scene.update(image="approved-start.png", video="previous-video.mp4", frame_policy=workflow.FRAME_POLICY)
    body = scene["body"]
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_show", AsyncMock())
    rewrite = AsyncMock(return_value="Hold side profile. Run right, transition to a walk at 5 s.")
    generate_image = AsyncMock()
    generate_video = AsyncMock()
    monkeypatch.setattr(workflow, "_rewrite_video_prompt", rewrite)
    monkeypatch.setattr(workflow, "_image", generate_image)
    monkeypatch.setattr(workflow, "_video", generate_video)

    asyncio.run(workflow.handle_text(update, session, "Герой бежит вправо и не поворачивает голову."))

    rewrite.assert_awaited_once()
    assert data["stage"] == "video_prompt"
    assert data["video_prompt_review"]["return_stage"] == "video"
    assert data["video_prompt_review"]["text"].splitlines() == [rewrite.return_value, VIDEO_NO_TEXT_RULE]
    assert scene["body"] == body and scene["image"] == "approved-start.png" and scene["video"] == "previous-video.mp4"
    generate_image.assert_not_awaited()
    generate_video.assert_not_awaited()


def test_scene_video_prompt_override_is_sent_without_boilerplate():
    scene = parse_script(PILOT_SCRIPT)[2]
    prompt = "At 0s: the alarm clock visibly vibrates with 06:00 on its display.\nAt 0.75s: the Hero presses the clock button."
    scene["video_prompt_override"] = prompt
    assert workflow._video_prompt(scene, 7, *frame_actions(scene)) == prompt
    scene["video_prompt_override"] = (
        "Do not add overlay text.\n"
        "Continue directly from the supplied last frame of the previous scene, matching the initial pose and composition.\n"
        + prompt
    )
    assert workflow._video_prompt(scene, 7, *frame_actions(scene)) == prompt
    outgoing = workflow._video_prompt_for_review(scene)
    assert 'the alarm clock visibly vibrates' in outgoing and '06:00' not in outgoing
    assert 'On-screen text policy:' in outgoing


def test_boss_only_retake_requires_approval_of_the_new_prompt(monkeypatch):
    session = {}
    workflow.initialize(session, "Сцена 1. Зеркало\nГерой смотрит в зеркало. Там появляется Босс.\nБосс: «Ну и куда ты в них сходил?»")
    data = session[workflow.KEY]
    data["stage"] = "video"
    scene = data["scenes"][0]
    scene.update(video="old.mp4", image="before.png", boss_image="after.png", frame_feedback={"image": "Большое зеркало"})
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    monkeypatch.setattr(workflow, "_save", lambda *_: None)
    monkeypatch.setattr(workflow, "_show", AsyncMock())
    monkeypatch.setattr(workflow, "_video", AsyncMock())

    asyncio.run(workflow.handle_text(update, session, "Перегенерировать"))
    assert data["stage"] == "video_prompt"
    text = data["video_prompt_review"]["text"]
    assert "Only Boss speaks." in text and "The Hero keeps his lips closed" in text
    assert "When Hero speaks" not in text
    assert "Большое зеркало" not in text and "Opening frame correction" not in text
    asyncio.run(workflow.handle_text(update, session, "ПРОМПТ:"))
    asyncio.run(workflow.handle_text(update, session, "ОК"))
    workflow._video.assert_not_awaited()
    asyncio.run(workflow.handle_text(update, session, "Камера неподвижна. Герой слушает."))
    updated = data["video_prompt_review"]["text"]
    assert updated.startswith("Камера неподвижна.") and "Only Boss speaks." in updated
    assert scene["video"] == "old.mp4"
    asyncio.run(workflow.handle_text(update, session, "ОК"))
    workflow._video.assert_awaited_once_with(update, data, scene, approved_prompt=updated)
    assert data["stage"] == "video"
def test_approved_camera_directive_goes_to_kling_but_not_still():
    from app.handlers import inner_boss_workflow as workflow

    move = 'Камера слегка приближается к часам после щелчка.'
    [scene] = parse_script(f'Сцена 1. Будильник · 7 секунд\nГерой выключает будильник.\nДвижение камеры: {move}')
    assert scene['camera_design']['camera_motion'] == move
    assert move not in ' '.join(frame_actions(scene))
    assert move in workflow._video_prompt_for_review(scene)
    scene['video_prompt_override'] = 'A locked camera watches the hero press the button.'
    assert move not in workflow._video_prompt_for_review(scene)
