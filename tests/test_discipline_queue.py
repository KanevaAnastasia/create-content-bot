import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from app import discipline_queue as q, state, session_store
from app.models import Base, DisciplineIdea, DisciplineQueueSchedule

START = datetime(2026, 11, 24, 6, tzinfo=timezone.utc)

@pytest.fixture
def db(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(q, 'SessionLocal', factory)
    from app import series_store
    monkeypatch.setattr(series_store, 'SessionLocal', factory)
    monkeypatch.setattr(q, 'owner_chat_id', lambda: 123)
    monkeypatch.setattr(state, 'SESSIONS', {})
    monkeypatch.setattr(state, 'get_loaded_session', lambda chat_id: state.SESSIONS.get(chat_id))
    monkeypatch.setattr(session_store, 'save_session', lambda *args: None)
    monkeypatch.setattr(session_store, 'load_session', lambda *args: None)
    from app import article_store
    monkeypatch.setattr(article_store, 'blocks_advertising', lambda chat_id: False)
    with factory() as s:
        s.add(DisciplineQueueSchedule(id=1, enabled=True, next_run_at=START))
        s.commit()
    yield factory
    engine.dispose()


def add(db, pos=1, **kwargs):
    with db() as s:
        row = DisciplineIdea(slug=f'test-{pos}', title=f'Идея {pos}', position=pos,
            mode='two_lives', series='Тест', episode=pos, script='Точный утверждённый текст.',
            direction='0–4: Вася открывает тетрадь. 4–8: Кнопка придерживает лист.',
            problem='Не начинаю учиться', hook='Пустой лист', payoff='Решена задача', sources=[], **kwargs)
        s.add(row); s.commit(); return row.id


def update(text):
    return SimpleNamespace(effective_chat=SimpleNamespace(id=123), message=SimpleNamespace(text=text, reply_text=AsyncMock()))


def click(action, idea_id):
    return SimpleNamespace(effective_chat=SimpleNamespace(id=123),
        callback_query=SimpleNamespace(data=f'dq:{action}:{idea_id}', from_user=SimpleNamespace(id=123), answer=AsyncMock()))


@pytest.mark.parametrize('required, delivered, approved, subtitled, expected', [
    (None, ['ru'], True, True, 'completed'),
    (['ru', 'en'], ['ru'], True, True, 'paused'),
    (['ru', 'en'], ['ru', 'en'], True, True, 'completed'),
    (['ru', 'en'], ['ru', 'en'], False, True, 'paused'),
    (['ru', 'en'], ['ru', 'en'], True, False, 'paused'),
])
def test_empty_chair_master_completes_a_detached_queue_card(db, required, delivered, approved, subtitled, expected):
    import uuid

    from app import empty_chair
    from app.models import GenerationArtifact, GenerationRun

    run_id = uuid.uuid4()
    idea_id = add(db, status='paused', run_id=str(run_id))
    with db() as session:
        session.get(DisciplineIdea, idea_id).mode = empty_chair.MODE
        session.add(GenerationRun(id=run_id, status='ready_for_production', language='ru', script='Три реплики.'))
        for language in delivered:
            session.add(GenerationArtifact(
                run_id=run_id, artifact_type=empty_chair.MASTER_ARTIFACT, label='Пустой стул',
                uri=f'file:///test-{language}.mp4', language=language,
                payload_json={'required_languages': required, 'subtitles_burned': subtitled, 'height': 3840},
            ))
        if approved:
            session.add(GenerationArtifact(run_id=run_id, artifact_type='publication_copy_approved',
                                           label='Описания', uri='db://test/approved'))
        session.commit()

    q.reconcile(123)

    with db() as session:
        assert session.get(DisciplineIdea, idea_id).status == expected


def test_due_cadence_order_and_no_catchup_burst(db):
    second=add(db,2); first=add(db,1)
    assert q.claim_due(START-timedelta(seconds=1)) is None
    assert q.claim_due(START)==str(first)
    assert q.claim_due(START+timedelta(days=9))==str(first)
    with db() as s:
        assert q.aware(s.get(DisciplineQueueSchedule,1).next_run_at)==START+timedelta(days=2)
        s.get(DisciplineIdea,first).status='completed';s.commit()
    assert q.claim_due(START+timedelta(days=9))==str(second)
    with db() as s:
        assert q.aware(s.get(DisciplineQueueSchedule,1).next_run_at)==START+timedelta(days=10)


def test_busy_generation_never_overwritten(db):
    add(db)
    state.SESSIONS[123]={'state':'waiting_scene_media','generation_run_id':'existing'}
    bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123,force=True))
    assert state.SESSIONS[123]['generation_run_id']=='existing'
    assert bot.send_message.await_count==1


def test_offer_does_not_call_model_and_survives_repeat_tick(db):
    idea=add(db);bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123,force=True))
    count=bot.send_message.await_count
    asyncio.run(q.deliver(bot,123))
    assert bot.send_message.await_count==count
    assert state.SESSIONS[123][q.KEY]==str(idea)
    assert state.SESSIONS[123]['state']==q.STATE


def test_skip_immediately_offers_next_and_preserves_cadence(db):
    first=add(db);second=add(db,2);bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123,force=True))
    with db() as s: next_at=s.get(DisciplineQueueSchedule,1).next_run_at
    asyncio.run(q.callback(click("s",first),SimpleNamespace(bot=bot)))
    assert state.SESSIONS[123][q.KEY]==str(second)
    with db() as s:
        assert s.get(DisciplineIdea,first).status=='skipped'
        assert s.get(DisciplineQueueSchedule,1).next_run_at==next_at


@pytest.mark.parametrize('slot', [1, 3])
def test_move_to_middle_offers_next_and_preserves_the_remaining_order(db, monkeypatch, slot):
    current = add(db, 10)
    queued = [add(db, pos) for pos in (20, 30, 40, 50)]
    archived = add(db, 60, status='completed')
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot, 123, force=True))
    buttons = bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard
    button = next(button for row in buttons for button in row if button.text == 'Убрать в середину очереди')
    assert button.callback_data == f'dq:m:{current}'
    with db() as s:
        next_at = s.get(DisciplineQueueSchedule, 1).next_run_at

    def pick_position(first, last):
        assert (first, last) == (1, 3)
        return slot

    monkeypatch.setattr(q, 'randint', pick_position)
    for _ in range(2):
        asyncio.run(q.callback(click('m', current), SimpleNamespace(bot=bot)))

    expected_order = queued.copy()
    expected_order.insert(slot, current)
    with db() as s:
        order = s.scalars(select(DisciplineIdea).where(DisciplineIdea.status.in_(['offered', 'pending']))
                          .order_by(DisciplineIdea.position, DisciplineIdea.created_at, DisciplineIdea.id)).all()
        assert [row.id for row in order] == expected_order
        assert order[0].status == 'offered'
        moved = s.get(DisciplineIdea, current)
        assert (moved.status, moved.delivery_index, moved.offered_at) == ('pending', 0, None)
        assert moved.script == 'Точный утверждённый текст.'
        assert s.get(DisciplineIdea, archived).position == 60
        assert s.get(DisciplineQueueSchedule, 1).next_run_at == next_at
    assert state.SESSIONS[123][q.KEY] == str(queued[0])


def test_move_to_middle_with_only_one_other_idea(db):
    current = add(db, status='offered')
    following = add(db, 2)
    bot = SimpleNamespace(send_message=AsyncMock())

    asyncio.run(q.callback(click('m', current), SimpleNamespace(bot=bot)))

    with db() as s:
        assert s.get(DisciplineIdea, current).status == 'pending'
        assert s.get(DisciplineIdea, following).status == 'offered'
    assert state.SESSIONS[123][q.KEY] == str(following)


def test_move_to_middle_without_another_idea_keeps_current_offer(db):
    current = add(db, status='offered')
    offer = {'state': q.STATE, q.KEY: str(current)}
    state.SESSIONS[123] = offer
    bot = SimpleNamespace(send_message=AsyncMock())

    asyncio.run(q.callback(click('m', current), SimpleNamespace(bot=bot)))

    with db() as s:
        assert s.get(DisciplineIdea, current).status == 'offered'
    assert state.SESSIONS[123] == offer
    assert 'других идей' in bot.send_message.await_args.args[1]


def test_move_to_middle_cannot_requeue_a_paused_generation(db):
    current = add(db, status='paused', run_id='existing')
    following = add(db, 2)
    bot = SimpleNamespace(send_message=AsyncMock())

    asyncio.run(q.deliver(bot, 123, force=True))
    buttons = bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard
    assert all(button.callback_data != f'dq:m:{current}' for row in buttons for button in row)
    asyncio.run(q.callback(click('m', current), SimpleNamespace(bot=bot)))

    with db() as s:
        row = s.get(DisciplineIdea, current)
        assert (row.status, row.run_id) == ('paused', 'existing')
        assert s.get(DisciplineIdea, following).status == 'pending'


def test_queue_resumes_after_move_commits_but_offer_session_cannot_be_cleared(db, monkeypatch):
    current = add(db, status='offered')
    following = add(db, 2)
    state.SESSIONS[123] = {'state': q.STATE, q.KEY: str(current)}
    bot = SimpleNamespace(send_message=AsyncMock())

    def fail_save(*args):
        raise RuntimeError('Session store unavailable')

    with monkeypatch.context() as broken:
        broken.setattr(session_store, 'save_session', fail_save)
        with pytest.raises(RuntimeError, match='Session store unavailable'):
            asyncio.run(q.callback(click('m', current), SimpleNamespace(bot=bot)))

    asyncio.run(q.deliver(bot, 123))

    with db() as s:
        assert s.get(DisciplineIdea, current).status == 'pending'
        assert s.get(DisciplineIdea, following).status == 'offered'
    assert state.SESSIONS[123][q.KEY] == str(following)


def test_accept_uses_exact_text_manual_approval_no_media(db):
    idea=add(db);bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123,force=True))
    asyncio.run(q.callback(click("a",idea),SimpleNamespace(bot=bot)))
    session=state.SESSIONS[123]
    assert session['story_voiceover_text']=='Точный утверждённый текст.'
    assert session['state']=='waiting_story_script_approval'
    assert session['discipline_narrative_mode']=='two_lives'
    assert session['story_visual_style']=='classic_cel_cartoon'
    assert session['directorial_notes']
    assert 'generation_run_id' not in session
    with db() as s: assert s.get(DisciplineIdea,idea).status=='in_progress'


def test_cancel_pauses_but_completion_requires_saved_final(db):
    idea=add(db,status='in_progress')
    state.SESSIONS[123]={q.KEY:str(idea),'state':'ready_for_production','social_descriptions_sent':False}
    q.reconcile(123)
    with db() as s: assert s.get(DisciplineIdea,idea).status=='in_progress'
    state.SESSIONS[123]['social_descriptions_sent']=True
    q.reconcile(123)
    with db() as s: assert s.get(DisciplineIdea,idea).status=='completed'
    second=add(db,2,status='in_progress');state.SESSIONS[123]={}
    q.reconcile(123)
    with db() as s: assert s.get(DisciplineIdea,second).status=='paused'


def test_delivery_failure_retries_only_unsent_chunks(db):
    idea=add(db);bot=SimpleNamespace(send_message=AsyncMock(side_effect=[None,RuntimeError('offline')]))
    with pytest.raises(RuntimeError):asyncio.run(q.deliver(bot,123,force=True))
    with db() as s:
        row=s.get(DisciplineIdea,idea);assert row.delivery_index==1
        expected=q.card_messages(row)[1]
    bot.send_message=AsyncMock()
    asyncio.run(q.deliver(bot,123))
    assert bot.send_message.await_args_list[0].args[1]==expected


def test_other_user_cannot_accept_or_skip(db):
    add(db);up=update(q.ACCEPT);up.effective_chat.id=999
    assert not asyncio.run(q.handle(up,SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))))


def test_pause_schedule_prevents_delivery(db):
    add(db,status='ready')
    with db() as s:s.get(DisciplineQueueSchedule,1).enabled=False;s.commit()
    bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123))
    bot.send_message.assert_not_awaited()


def test_cold_start_restores_busy_session_before_offering(db, monkeypatch):
    add(db)
    saved={'state':'waiting_scene_media', 'generation_run_id':'saved-run'}
    monkeypatch.setattr(session_store,'load_session',lambda chat:saved)
    bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123,force=True))
    assert state.SESSIONS[123] is saved
    assert state.SESSIONS[123]['generation_run_id']=='saved-run'


def test_storage_read_failure_never_overwrites_dialogue(db, monkeypatch):
    add(db)
    def fail(chat): raise RuntimeError('DB unavailable')
    monkeypatch.setattr(session_store,'load_session',fail)
    bot=SimpleNamespace(send_message=AsyncMock())
    with pytest.raises(RuntimeError):asyncio.run(q.deliver(bot,123,force=True))
    assert not state.SESSIONS
    bot.send_message.assert_not_awaited()


def test_admin_skipped_offer_does_not_block_next_card(db):
    first=add(db);second=add(db,2);bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123,force=True))
    with db() as s:s.get(DisciplineIdea,first).status='skipped';s.commit()
    asyncio.run(q.deliver(bot,123,force=True))
    assert state.SESSIONS[123][q.KEY]==str(second)


def test_repeated_old_skip_cannot_skip_next_card(db):
    first=add(db);second=add(db,2);bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123,force=True))
    for _ in range(2):asyncio.run(q.callback(click('s',first),SimpleNamespace(bot=bot)))
    with db() as s:assert s.get(DisciplineIdea,second).status=='offered'
    assert state.SESSIONS[123][q.KEY]==str(second)


def test_later_frees_chat_and_reopens_only_on_request(db):
    idea=add(db);bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123,force=True))
    asyncio.run(q.callback(click('l',idea),SimpleNamespace(bot=bot)))
    assert not state.SESSIONS[123]
    before=bot.send_message.await_count
    asyncio.run(q.deliver(bot,123))
    assert bot.send_message.await_count==before
    asyncio.run(q.deliver(bot,123,force=True))
    assert state.SESSIONS[123][q.KEY]==str(idea)


def test_admin_skip_during_send_cannot_be_revived(db):
    idea=add(db)
    async def send(*args,**kwargs):
        with db() as s:s.get(DisciplineIdea,idea).status='skipped';s.commit()
    bot=SimpleNamespace(send_message=AsyncMock(side_effect=send))
    asyncio.run(q.deliver(bot,123,force=True))
    with db() as s:assert s.get(DisciplineIdea,idea).status=='skipped'


def test_accept_send_failure_can_reopen_exact_script(db):
    idea=add(db);bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123,force=True))
    bot.send_message=AsyncMock(side_effect=RuntimeError('offline'))
    with pytest.raises(RuntimeError):asyncio.run(q.callback(click('a',idea),SimpleNamespace(bot=bot)))
    bot.send_message=AsyncMock()
    asyncio.run(q.deliver(bot,123,force=True))
    assert 'Точный утверждённый текст.' in bot.send_message.await_args.args[1]
    assert bot.send_message.await_args.kwargs['reply_markup'] is not None


def test_paused_can_restart_text_without_generating(db):
    idea=add(db,status='paused');bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.callback(click('r',idea),SimpleNamespace(bot=bot)))
    assert state.SESSIONS[123]['state']=='waiting_story_script_approval'
    assert state.SESSIONS[123]['story_english_requested'] is True


def test_scheduled_idea_requests_english_before_media_generation(db):
    idea = add(db, status='offered')
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.callback(click('a', idea), SimpleNamespace(bot=bot)))
    session = state.SESSIONS[123]
    assert session['story_english_requested'] is True
    assert session['story_voiceover_text'] == 'Точный утверждённый текст.'
    # EN visuals are enabled only after its narration is prepared and approved.
    assert session['target_languages'] == ['ru']


def test_book_idea_creates_only_a_text_draft_when_selected(db, monkeypatch):
    from app import story_generation

    idea = add(db, status='offered')
    with db() as session:
        row = session.get(DisciplineIdea, idea)
        row.mode = 'book_ideas'
        row.series = 'Главные идеи книги за минуту'
        row.title = 'Атомные привычки'
        row.script = ''
        row.direction = 'Показать сигналы привычек и четыре закона.'
        session.commit()
        assert 'Черновик идеи' in q.card_messages(row)[0]
        assert '\nТекст озвучки\n' not in q.card_messages(row)[0]

    def generate(source, *, discipline_mode):
        assert 'Атомные привычки' in source
        assert 'Показать сигналы привычек' in source
        assert discipline_mode == 'book_ideas'
        return {'title': 'Привычки в действии', 'voiceover_text': 'Вася кладёт книгу рядом с чашкой.'}

    monkeypatch.setattr(story_generation, 'generate_story_voiceover', generate)
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.callback(click('a', idea), SimpleNamespace(bot=bot)))
    session = state.SESSIONS[123]
    assert session['state'] == 'waiting_story_script_approval'
    assert session['story_visual_style'] == 'light_book_2d'
    assert session['series_title_by_lang']['ru'] == 'Главные идеи книги за минуту'
    assert session['story_voiceover_text'] == 'Вася кладёт книгу рядом с чашкой.'
    assert session['story_voiceover_versions']
    assert 'generation_run_id' not in session


def test_failed_book_draft_keeps_the_offer_available(db, monkeypatch):
    from app import story_generation

    idea = add(db, status='offered')
    with db() as session:
        row = session.get(DisciplineIdea, idea)
        row.mode = 'literary_story'
        row.script = ''
        session.commit()
    state.SESSIONS[123] = {'state': q.STATE, q.KEY: str(idea)}

    def generate(*args, **kwargs):
        raise ValueError('Draft unavailable')

    monkeypatch.setattr(story_generation, 'generate_story_voiceover', generate)
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.callback(click('a', idea), SimpleNamespace(bot=bot)))
    assert state.SESSIONS[123]['state'] == q.STATE
    assert bot.send_message.await_args.kwargs['reply_markup'] == q.markup(str(idea))
    with db() as session:
        assert session.get(DisciplineIdea, idea).status == 'offered'


def test_review_plan_is_visible_but_never_added_to_approved_voice(db):
    idea=add(db,review_plan='Проверить удержание через72часа.')
    with db() as s:
        row=s.get(DisciplineIdea,idea)
        assert any('через72часа' in m for m in q.card_messages(row))
        session=q.build_story_session(row)
        assert 'через72часа' not in session['story_source_text']
        assert session['story_voiceover_text']==row.script


def test_queue_script_refinement_can_use_fact_notes_and_preserves_current_text_on_failure(db, monkeypatch):
    from app.handlers import handlers_state_scene as handler
    from app.story_generation import StoryVoiceoverFeedbackError, archive_story_voiceover_version

    idea = add(db)
    with db() as s:
        row = s.get(DisciplineIdea, idea)
        row.sources = [{'url': 'https://example.com/study', 'note': 'Обзор 317 экспериментов.'}]
        s.commit()
        session = q.build_story_session(row)
    prior = archive_story_voiceover_version(session, {
        'title': session['story_title'], 'voiceover_text': session['story_voiceover_text'],
    }, stage='refinement', feedback='Дайте точное число экспериментов.')
    monkeypatch.setattr(handler, 'SESSIONS', state.SESSIONS)

    def reject_example(_source, **kwargs):
        assert kwargs['source_notes'] == ['Обзор 317 экспериментов.']
        assert kwargs['previous_feedback'] == 'Дайте точное число экспериментов.'
        raise StoryVoiceoverFeedbackError('В конце нет объяснения.')

    monkeypatch.setattr(handler, 'generate_story_voiceover', reject_example)
    up = update('Добавьте объяснение в конце.')
    asyncio.run(handler._handle_waiting_story_script_approval_state(up, None, chat_id=123, session=session,
                                                                   text=up.message.text))

    assert session['state'] == 'waiting_story_script_approval'
    assert session['story_voiceover_text'] == 'Точный утверждённый текст.'
    assert session['story_voiceover_versions'] == [prior]
    assert 'В конце нет объяснения.' in up.message.reply_text.await_args.args[0]
    assert up.message.reply_text.await_args.kwargs['reply_markup'] is not None


def test_article_work_cannot_be_overwritten_by_old_card(db,monkeypatch):
    from app import article_store
    idea=add(db,status='offered')
    monkeypatch.setattr(article_store,'blocks_advertising',lambda chat_id:True)
    bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.callback(click('a',idea),SimpleNamespace(bot=bot)))
    assert not state.SESSIONS
    with db() as s:assert s.get(DisciplineIdea,idea).status=='offered'


def test_selected_craft_reaches_storyboard_but_analytics_does_not(db):
    idea=add(db,review_plan='Ведущий приём внимания\nПовтор с нарушением.\n\n'
        'Операторское решение\nЛинейка и карандаш на одной диагонали.\n\n'
        'Анимационное решение\nПауза перед касанием.\n\nПосле публикации\nЗамерить пересылки.')
    with db() as s:
        story=q.build_story_session(s.get(DisciplineIdea,idea))
    assert 'одной диагонали' in story['story_source_text']
    assert 'Пауза перед касанием' in story['story_source_text']
    assert 'Замерить пересылки' not in story['story_source_text']
    assert story['story_voiceover_text']=='Точный утверждённый текст.'

@pytest.mark.parametrize('approved,english_status,expected', [(True,'success','completed'), (False,'success','paused'), (True,'running','paused')])
def test_completion_survives_leaving_chat(db, approved, english_status, expected):
    import uuid
    from app.models import GenerationArtifact
    run_id=uuid.uuid4()
    idea=add(db,status='paused',run_id=str(run_id))
    with db() as s:
        for language,status in [('ru','success'),('en',english_status)]:
            s.add(GenerationArtifact(run_id=run_id,artifact_type='final_build_status',label='final',uri='test:'+language,language=language,payload_json={'variant':'titled_subtitled_music','status':status}))
        if approved:
            s.add(GenerationArtifact(run_id=run_id,artifact_type='publication_copy_approved',label='copy',uri='test:copy',payload_json={}))
        s.commit()
    state.SESSIONS[123]={'state':'state_waiting_first_step_generate_text'}
    q.reconcile(123)
    with db() as s: assert s.get(DisciplineIdea,idea).status==expected


def test_manual_queue_can_open_from_empty_start_menu(db):
    idea=add(db)
    state.SESSIONS[123]={'state':'state_waiting_first_step_generate_text','selected_project_key':'discipline'}
    bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot,123,force=True))
    assert state.SESSIONS[123][q.KEY]==str(idea)
    assert state.SESSIONS[123]['state']==q.STATE
    assert any(q.ACCEPT==button.text for call in bot.send_message.call_args_list
               for row in getattr(call.kwargs.get('reply_markup'),'inline_keyboard',[]) for button in row)


def test_learning_series_voice_and_bilingual_titles(db):
    from app.models import ContentSeries
    from app.discipline_modes import LEARNING, MALE_VOICE_ID
    from app.project_profiles import resolve_story_voice_id
    from app.editorial_titles import discipline_series_hierarchy
    from app.session_store import _CHAT_SESSION_CACHE_KEYS
    idea_id = add(db)
    with db() as s:
        series = ContentSeries(slug='learning', title_ru='Учимся учиться',
                               title_en='Learning to Learn', narrator_voice_id='anastasia-test')
        s.add(series)
        row = s.get(DisciplineIdea, idea_id)
        row.mode = LEARNING
        row.content_series = series
        s.commit()
        session = q.build_story_session(row)
    assert session['state'] == 'waiting_story_style_choice'
    assert 'story_visual_style' not in session
    assert session['story_voiceover_text'] == 'Точный утверждённый текст.'
    assert resolve_story_voice_id(session) == 'anastasia-test'
    assert session['story_english_requested'] is True
    assert 'series_voice_id' in _CHAT_SESSION_CACHE_KEYS
    assert 'discipline_content_series_id' in _CHAT_SESSION_CACHE_KEYS
    assert session['series_counter_by_lang'] == {'ru': 'Метод 1', 'en': 'Method 1'}
    assert discipline_series_hierarchy(session, {'ru': 'Активное вспоминание'})['ru'] == [
        'Учимся учиться', 'Активное вспоминание', 'Метод 1']
    session.pop('series_voice_id')
    assert resolve_story_voice_id(session) == MALE_VOICE_ID


def test_series_rename_overrides_stale_live_title_metadata(db):
    from app.models import ContentSeries
    from app.editorial_titles import ensure_discipline_series_hierarchy
    from app.discipline_modes import LEARNING, MODE_KEY
    with db() as s:
        series = ContentSeries(slug='renamed', title_ru='Учимся учиться', title_en='Learning to Learn')
        s.add(series); s.commit(); series_id = str(series.id)
    session = {'selected_project_key': 'discipline', MODE_KEY: LEARNING,
               'discipline_content_series_id': series_id,
               'series_title_by_lang': {'ru': 'Учиться учиться', 'en': 'Learning to Learn'},
               'series_counter_by_lang': {'ru': 'Метод 1', 'en': 'Method 1'},
               'overlay_title_by_lang': {'ru': 'Активное вспоминание', 'en': 'Active Recall'}}
    style = ensure_discipline_series_hierarchy(session, {'editorial_style_id': '9',
        'editorial_hierarchy_by_lang': {'ru': ['Учиться учиться', 'Активное вспоминание', 'Метод 1']}})
    assert session['series_title_by_lang']['ru'] == 'Учимся учиться'
    assert style['editorial_hierarchy_by_lang']['ru'][0] == 'Учимся учиться'
    assert style['editorial_hierarchy_by_lang']['en'][0] == 'Learning to Learn'
    assert style['editorial_style_id'] == '9'


def test_boss_morning_card_does_not_replace_an_active_project(db):
    idea = add(db)
    with db() as s:
        s.get(DisciplineIdea, idea).mode = 'inner_boss'
        s.commit()
    original = {'state': 'waiting_scene_media', 'generation_run_id': 'existing'}
    state.SESSIONS[123] = dict(original)
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(q.deliver(bot, 123))
    count = bot.send_message.await_count
    assert count > 1
    assert bot.send_message.await_args.kwargs['reply_markup'] == q.markup(str(idea))
    assert state.SESSIONS[123] == original
    asyncio.run(q.deliver(bot, 123))
    assert bot.send_message.await_count == count

    asyncio.run(q.callback(click('a', idea), SimpleNamespace(bot=bot)))
    assert state.SESSIONS[123] == original
    state.SESSIONS[123] = {}
    asyncio.run(q.callback(click('a', idea), SimpleNamespace(bot=bot)))
    assert state.SESSIONS[123]['discipline_narrative_mode'] == 'inner_boss'
