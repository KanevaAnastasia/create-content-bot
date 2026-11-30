import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image
from app import story_style_previews as previews
from app.handlers import handlers_state_start as start


def test_catalog_contains_all_seventeen_valid_references():
    styles = [style for _, style in previews.catalog()]
    assert len(styles) == 17
    for style in styles:
        with Image.open(previews.ROOT / (style.get('preview_path') or style['reference_path'])) as image:
            image.verify()


def test_pages_have_matching_photos_descriptions_and_buttons():
    all_labels=[]
    for page, count in [(0,17),(1,17),(2,17)]:
        session={previews.PAGE_KEY:page}
        message=SimpleNamespace(reply_photo=AsyncMock())
        assert asyncio.run(previews.send_story_style_previews(message,session))
        calls=message.reply_photo.await_args_list
        assert len(calls)==count
        for call, (number, key, style) in zip(calls,previews.page_items(session)):
            label=previews.choice_label(number,style)
            caption=call.kwargs['caption']
            assert caption == label + '\n' + (style.get('description') or previews.DESCRIPTIONS[style['label']])
            assert [label] in previews.page_rows(session)
            assert label in previews.page_description(session)
            assert previews.resolve_choice(label)==style['label']
            all_labels.append(label)
    assert len(set(all_labels))==17


def test_delivery_failure_keeps_style_choice_available(monkeypatch):
    message=SimpleNamespace(reply_photo=AsyncMock(side_effect=RuntimeError('offline')),reply_text=AsyncMock())
    session={'state':start.STATE_WAITING_STORY_STYLE_CHOICE}
    result=asyncio.run(start._handle_waiting_story_style_choice_state(
        SimpleNamespace(message=message),None,chat_id=1,session=session,text=previews.PREVIEW_BUTTON))
    assert result and session['state']==start.STATE_WAITING_STORY_STYLE_CHOICE
    assert 'повторить' in message.reply_text.await_args.args[0]
    assert previews.PREVIEW_BUTTON in [b.text for row in start._story_style_choice_markup().keyboard for b in row]


def test_english_choice_shows_previews_before_style_menu(monkeypatch):
    monkeypatch.setattr(start,'SESSIONS',{})
    message=SimpleNamespace(reply_photo=AsyncMock(),reply_text=AsyncMock())
    session={}
    asyncio.run(start._handle_waiting_story_english_choice_state(
        SimpleNamespace(message=message),None,chat_id=1,session=session,text='Нет'))
    assert message.reply_photo.await_count==17
    assert session['state']==start.STATE_WAITING_STORY_STYLE_CHOICE


def test_show_all_preserves_story_and_ignores_saved_page():
    message=SimpleNamespace(reply_photo=AsyncMock(),reply_text=AsyncMock())
    update=SimpleNamespace(message=message)
    session={'state':start.STATE_WAITING_STORY_STYLE_CHOICE,'user_input':'Моя история',previews.PAGE_KEY:2}
    asyncio.run(start._handle_waiting_story_style_choice_state(
        update,None,chat_id=1,session=session,text=previews.PREVIEW_BUTTON))
    assert message.reply_photo.await_count==17
    assert session['state']==start.STATE_WAITING_STORY_STYLE_CHOICE
    assert session['user_input']=='Моя история'
    assert previews.NEXT_BUTTON not in sum(previews.page_rows(session),[])
    assert previews.PREVIOUS_BUTTON not in sum(previews.page_rows(session),[])


def test_numbered_choice_enters_existing_generation_flow(monkeypatch):
    proceed=AsyncMock(return_value=True)
    monkeypatch.setattr(start,'_start_initial_story_voiceover',proceed)
    monkeypatch.setattr(start,'SESSIONS',{})
    update=SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    session={}
    asyncio.run(start._handle_waiting_story_style_choice_state(
        update,None,chat_id=1,session=session,text='12. Пастельные мелки'))
    assert session[start.STORY_VISUAL_STYLE_SESSION_KEY]=='oil_pastel'
    proceed.assert_awaited_once()


def test_discipline_groups_examples_without_changing_menu_numbers(monkeypatch, tmp_path):
    scene_dir = tmp_path / "scenes"
    scene_dir.mkdir()
    session = {"selected_project_key": "discipline", "discipline_narrative_mode": "lives_archive"}
    entries = previews.page_items(session)
    for _, key, _ in entries:
        Image.new("RGB", (180, 100), "teal").save(scene_dir / (key + ".jpg"))
    Image.new("RGB", (180, 100), "orange").save(scene_dir / "primary.jpg")
    monkeypatch.setattr(previews, "DISCIPLINE_SCENE_DIR", scene_dir)
    message = SimpleNamespace(reply_photo=AsyncMock())
    assert asyncio.run(previews.send_story_style_previews(message, session))
    calls = message.reply_photo.await_args_list
    assert len(calls) == 3
    expected_labels = [previews.choice_label(number, style) for number, _, style in entries] + ["Основной"]
    for index, call in enumerate(calls):
        with Image.open(BytesIO(call.kwargs["photo"])) as board:
            assert board.format == "JPEG"
            assert board.width >= 1000
        assert call.kwargs["caption"].splitlines() == expected_labels[index * 4:(index + 1) * 4]
    assert previews.resolve_choice("9", session) == "Кукольная миниатюра"
