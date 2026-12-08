import asyncio
from types import SimpleNamespace

import pytest

from app import discipline_modes as modes
from app.story_generation import enforce_discipline_narrative_cast, ensure_story_video_camera_safety
from app.handlers import handlers_state_media
from app.handlers.handlers_state_media import _scene_video_prompt_for_language, _advance_scene_media_after_current
from app.scene_media_candidates import register_video_candidate, selected_image_bytes_for_video


def test_environment_exception_removes_cast_and_stale_refs():
    scene = {'discipline_cast_override': 'environment_only', 'characters': ['v'], 'references': {'v': 'old'}}
    normal = {'characters': []}
    enforce_discipline_narrative_cast([scene, normal], [
        {'id': 'v', 'display_name': 'Василий'}, {'id': 'discipline_knopka', 'display_name': 'Кнопка'}])
    assert scene['characters'] == [] and scene['references'] == {}
    assert 'v' in normal['characters']


def test_explicit_reveal_removes_old_boundary_guard_at_generation():
    guarded = ensure_story_video_camera_safety('Move forward into the courtyard.')
    assert 'source-image boundaries' in guarded
    scene = {'generation_mode': 'story', 'story_camera_reveal_requested': True, 'video_prompt_by_lang': {'ru': guarded}}
    assert _scene_video_prompt_for_language(scene, 'ru') == 'Move forward into the courtyard.'


def test_continuation_only_skips_image_step_for_approved_source():
    source = {'candidate_id': 'source', 'approved_for_production': False}
    session = {'production': {'json_plan': [
        {'video_candidates_by_lang': {'ru': [source]}},
        {'continuation_source_video_candidate_id': 'source', 'image_candidates': [{'approved_for_video': True}]}]}}
    _advance_scene_media_after_current(session, 0)
    assert session['scene_media_substep'] == 'start_prompt'
    source['approved_for_production'] = True
    _advance_scene_media_after_current(session, 0)
    assert session['scene_media_substep'] == 'video_prompt'
    session['production']['json_plan'][1].update(
        project_slug='discipline', end_frame_requested=True, end_frame_prompt='Покажи готовую надпись.',
        story_approved_lettering={'end': 'Show "Try again tomorrow" on the screen.'},
    )
    _advance_scene_media_after_current(session, 0)
    assert session['scene_media_substep'] == 'end_prompt'
    session['production']['json_plan'][0]['video_candidates_by_lang']['ru'].append(
        {'candidate_id': 'replacement', 'approved_for_production': True})
    _advance_scene_media_after_current(session, 0)
    assert session['scene_media_substep'] == 'start_prompt'


def test_continuity_flags_survive_database_prompt_restore():
    from app.generation_store import merge_scene_prompt_payload
    flags = {'discipline_cast_override': 'environment_only', 'story_camera_reveal_requested': True,
             'continuation_source_video_candidate_id': 'source'}
    scene = {}
    merge_scene_prompt_payload(scene, {'prompt_meta_json': flags})
    assert all(scene[k] == v for k, v in flags.items())


@pytest.mark.parametrize("path", ["manual_button", "planned", "ai_approve"])
@pytest.mark.parametrize("ending", [None, "lettering", "camera"])
def test_continue_previous_video_uses_exact_last_frame_and_skips_image_generation(monkeypatch, path, ending):
    previous = {}
    source = register_video_candidate(previous, language="ru", video_bytes=b"approved-video")
    source["approved_for_production"] = True
    current = {
        "model": "kling_3_0",
        "generation_mode": "story",
        "speech_by_lang": {"ru": "Продолжаем."},
        "video_approvals_by_lang": {"ru": False},
    }
    if ending:
        current.update(
            project_slug="discipline", end_frame_requested=True,
            end_frame_prompt="Экран крупным планом после действия.",
        )
        if ending == "lettering":
            current["story_approved_lettering"] = {"end": 'Show "Try again tomorrow" on the screen.'}
        else:
            current["camera_design"] = {"planned_move": "dolly_in", "end_framing": "Крупный план экрана."}
    if path != "manual_button":
        current[modes.MODE_KEY] = modes.FLOW
    session = {
        "target_languages": ["ru"],
        "image_scene_index": 1,
        "scene_media_substep": "start_prompt",
        "production": {"json_plan": [previous, current]},
    }
    extracted_from = []
    monkeypatch.setattr(
        handlers_state_media,
        "extract_last_video_frame",
        lambda *, video_bytes=None, video_path=None: extracted_from.append(video_bytes) or b"final-frame",
    )
    sent = []

    async def fake_send_next(_update, _session):
        sent.append(True)
        if path == "ai_approve":
            _session["state"] = handlers_state_media.STATE_READY_FOR_PRODUCTION

    monkeypatch.setattr(handlers_state_media, "_send_next_scene_media_step", fake_send_next)
    monkeypatch.setattr(handlers_state_media, "_persist_image_candidate_best_effort", lambda *args, **kwargs: None)
    monkeypatch.setattr(handlers_state_media, "_persist_image_state_best_effort", lambda *args, **kwargs: None)

    class Message:
        async def reply_text(self, text, **_kwargs):
            return text

    update = SimpleNamespace(message=Message())
    if path == "ai_approve":
        session[handlers_state_media.SCENE_MEDIA_APPROVE_MODE_SESSION_KEY] = handlers_state_media.SCENE_MEDIA_APPROVE_MODE_AI
        result = asyncio.run(handlers_state_media._run_scene_media_ai_approve(
            update, context=None, chat_id=1, session=session,
        ))
    else:
        approve = (handlers_state_media._approve_planned_scene_start if path == "planned"
                   else handlers_state_media._continue_scene_from_previous_video)
        result = asyncio.run(approve(update, session=session, scene=current, idx=1))

    assert result is True
    assert extracted_from == [b"approved-video"]
    assert sent == [True]
    assert session["scene_media_substep"] == ("end_prompt" if ending else "video_prompt")
    assert current["end_frame_requested"] is bool(ending)
    assert current["continuation_source_video_candidate_id"] == source["candidate_id"]
    assert selected_image_bytes_for_video(current, kind="start") == b"final-frame"
    assert current["image_candidates"][-1]["approved_for_video"] is True


@pytest.mark.parametrize('transition', [False, True])
@pytest.mark.parametrize('approved_video', [False, True])
@pytest.mark.parametrize('approved_end', [False, True])
def test_story_composition_reference_stays_in_location(monkeypatch, transition, approved_video, approved_end):
    from app.handlers.handlers_media_scene import story_match_reference
    from app.scene_media_candidates import register_image_candidate
    from app import video_frame_extraction

    previous = {}
    end = register_image_candidate(previous, kind='end', image_bytes=b'approved-keyframe')
    end['approved_for_video'] = approved_end
    video = register_video_candidate(previous, language='ru', video_bytes=b'video')
    video['approved_for_production'] = approved_video
    current = {'generation_mode': 'story', 'location_transition': transition,
               'opening_match_pose': 'Keep the workshop bench and vacuum in place.',
               'model': 'kling_3_0', 'text': 'Следующая сцена.'}
    session = {'target_languages': ['ru'], 'production': {'json_plan': [previous, current]}}
    extracted = []

    def extract(*, video_bytes):
        extracted.append(video_bytes)
        return b'approved-clip-last-frame'

    monkeypatch.setattr(video_frame_extraction, 'extract_last_video_frame', extract)
    expected = None
    if not transition:
        if approved_video:
            expected = b'approved-clip-last-frame'
        elif approved_end:
            expected = b'approved-keyframe'

    assert asyncio.run(story_match_reference(session, current, 1)) == expected
    assert extracted == ([b'video'] if approved_video and not transition else [])


def test_story_end_generation_limits_references_to_the_current_shot(monkeypatch):
    from app.scene_media_candidates import register_image_candidate

    previous = {'generation_mode': 'story', 'characters': ['previous']}
    current = {
        'generation_mode': 'story', 'characters': ['current'],
        'story_prop_ids': ['cardboard_cyclone'],
        'story_prop_descriptions': {'cardboard_cyclone': 'Корпус из гофрокартона'},
        'start_frame_prompt': 'Один картонный циклон в руке и тканевый мешок в пылесосе.',
        'end_frame_prompt': 'Один циклон в корпусе. Мешок лежит рядом на столе.',
        'end_frame_requested': True,
    }
    register_image_candidate(current, kind='start', image_bytes=b'current-start')['approved_for_video'] = True
    references = []
    prompts = []

    def load_references(scene, **kwargs):
        return [b'current-ref' if scene is current else b'previous-ref']

    async def generate(prompt, *, reference_images, **kwargs):
        references.extend(reference_images)
        prompts.append(prompt)
        return SimpleNamespace(data=b'end-frame', model='test-image')

    async def reply(*args, **kwargs):
        return None

    monkeypatch.setattr(handlers_state_media, '_load_scene_reference_images', load_references)
    monkeypatch.setattr(handlers_state_media, '_generate_scene_image_result', generate)
    monkeypatch.setattr(handlers_state_media, '_safe_reply_photo', reply)
    monkeypatch.setattr(handlers_state_media, '_send_next_scene_media_step', reply)
    monkeypatch.setattr(handlers_state_media, '_persist_image_candidate_best_effort', lambda *args, **kwargs: None)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=reply))
    session = {'target_languages': ['ru'], 'production': {'json_plan': [previous, current]}}

    assert asyncio.run(handlers_state_media._scene_media_end_ok(update, session=session, scene=current, idx=1))
    assert references == [b'current-start', b'current-ref']
    assert 'разные ракурсы одного предмета' in prompts[0]


def test_story_start_generation_prioritizes_approved_end_frame(monkeypatch):
    from app.scene_media_candidates import register_image_candidate

    previous = {'generation_mode': 'story'}
    register_image_candidate(previous, kind='end', image_bytes=b'approved-keyframe')['approved_for_video'] = True
    current = {
        'generation_mode': 'story', 'characters': ['inventor'],
        'start_frame_prompt': 'Один картонный циклон в руке и тканевый мешок в пылесосе.',
        'opening_match_pose': 'Тот же бытовой пылесос.',
    }
    requests = []

    async def generate(prompt, *, reference_images, **kwargs):
        requests.append((prompt, reference_images))
        return SimpleNamespace(data=b'start-frame', model='test-image')

    async def reply(*args, **kwargs):
        return None

    monkeypatch.setattr(handlers_state_media, '_load_scene_reference_images', lambda *args, **kwargs: [b'prop-sheet', b'approved-keyframe'])
    monkeypatch.setattr(handlers_state_media, '_generate_scene_image_result', generate)
    monkeypatch.setattr(handlers_state_media, '_safe_reply_photo', reply)
    monkeypatch.setattr(handlers_state_media, '_send_next_scene_media_step', reply)
    monkeypatch.setattr(handlers_state_media, '_persist_image_candidate_best_effort', lambda *args, **kwargs: None)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=reply))
    session = {'target_languages': ['ru'], 'production': {'json_plan': [previous, current]}}

    assert asyncio.run(handlers_state_media._scene_media_start_ok(update, session=session, scene=current, idx=1))
    [(prompt, references)] = requests
    assert references == [b'approved-keyframe', b'prop-sheet']
    assert 'Изображение №1 показывает утверждённый финал предыдущей сцены' in prompt
    assert current['start_frame_ref_count'] == 2
