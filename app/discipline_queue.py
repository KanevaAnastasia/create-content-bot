"""Owner's durable, approval-first editorial queue. No model calls on a timer."""
from __future__ import annotations
import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from random import randint
from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from .db import SessionLocal
from .models import DisciplineIdea, DisciplineQueueSchedule, GenerationArtifact
from .advertising_queue import aware, chat_lock, owner_chat_id, session_is_busy
from .discipline_modes import BOOK_IDEAS, LITERARY
from . import empty_chair

logger = logging.getLogger('bot.discipline_queue')
KEY = 'discipline_queue_idea_id'
STATE = 'discipline_queue_offer'
OPEN = 'Очередь Дисциплины'
ACCEPT = 'Разобрать и создать'
SKIP = 'Отклонить и следующая'
LATER = 'Оставить на потом'
MOVE_TO_MIDDLE = 'Убрать в середину очереди'
ACTIVE = ('ready', 'offered', 'deferred', 'in_progress', 'paused')


def markup(idea_id=None, *, paused=False):
    if not idea_id:
        return None
    buttons = [
        [InlineKeyboardButton('Заново с текста' if paused else ACCEPT, callback_data=f'dq:{"r" if paused else "a"}:{idea_id}')],
        [InlineKeyboardButton(SKIP, callback_data=f'dq:s:{idea_id}')],
        [InlineKeyboardButton(LATER, callback_data=f'dq:l:{idea_id}')],
    ]
    if not paused:
        buttons.append([InlineKeyboardButton(MOVE_TO_MIDDLE, callback_data=f'dq:m:{idea_id}')])
    return InlineKeyboardMarkup(buttons)


def _pending_ideas():
    return (select(DisciplineIdea).where(DisciplineIdea.status == 'pending')
        .order_by(DisciplineIdea.position, DisciplineIdea.created_at, DisciplineIdea.id)
        .with_for_update())


def _next(db):
    return db.scalars(_pending_ideas().limit(1)).first()


def _move_to_middle(db, row):
    pending = list(db.scalars(_pending_ideas()))
    if not pending:
        return False
    # Keep the first waiting idea next and insert before the last when possible.
    pending.insert(randint(1, max(1, len(pending) - 1)), row)
    for position, idea in enumerate(pending, start=1):
        idea.position = position
    row.status = 'pending'
    row.delivery_index = 0
    row.offered_at = None
    pending[0].status = 'ready'
    return True


def claim_due(now=None, *, force=False):
    now = now or datetime.now(timezone.utc)
    with SessionLocal() as db:
        schedule = db.get(DisciplineQueueSchedule, 1, with_for_update=True)
        if not schedule or (not schedule.enabled and not force):
            return None
        active = db.scalars(select(DisciplineIdea).where(DisciplineIdea.status.in_(ACTIVE))
                            .order_by(DisciplineIdea.position)).first()
        if active:
            if active.status == 'deferred':
                if not force and now < aware(schedule.next_run_at):
                    return None
                active.status = 'ready'
                active.delivery_index = 0
                while aware(schedule.next_run_at) <= now:
                    schedule.next_run_at = aware(schedule.next_run_at) + timedelta(days=2)
                db.commit()
            return str(active.id)
        if not force and now < aware(schedule.next_run_at):
            return None
        row = _next(db)
        # Skip missed dates without a burst. An empty queue keeps its cadence too.
        next_at = aware(schedule.next_run_at)
        while next_at <= now:
            next_at += timedelta(days=2)
        schedule.next_run_at = next_at
        if row:
            row.status = 'ready'
        db.commit()
        return str(row.id) if row else None


def _needs_text_draft(row):
    return row.mode in {BOOK_IDEAS, LITERARY} and not row.script.strip()


def card_messages(row):
    from .discipline_modes import DAY_STORY, LABELS
    from .day_story_silent import END_TITLE

    narration_block = (f'Звук и титр\nБез озвучки и субтитров. Звуки действий по сценам, музыка по выбору. '
                       f'В финале титр «{END_TITLE}». Его оформление согласуем после клипов.'
                       if row.mode == DAY_STORY and not row.script.strip() else f'Текст озвучки\n{row.script}')
    if _needs_text_draft(row):
        narration_block = 'Черновик идеи. Текст озвучки подготовим после выбора карточки.'
    blocks = [
        f'Дисциплина · {row.series} · {row.episode}\n{row.title}\n\n'
        f'Знакомая проблема\n{row.problem}\n\nПервые секунды\n{row.hook}\n\n'
        f'Режим: {LABELS.get(row.mode, row.mode)}\n\n{narration_block}',
        f'Видеоряд\n{row.direction}\n\nРазвязка\n{row.payoff}',
    ]
    if row.sources:
        blocks.append('Источники и референсы\n' + '\n'.join(
            f"{s.get('note', '')}\n{s.get('url', '')}" for s in row.sources))
    if row.review_plan:
        blocks.append('Почему так снимаем и как проверяем\n' + row.review_plan)
    return [block[i:i+3500] for block in blocks for i in range(0, len(block), 3500)]


def story_source_notes(idea_id):
    try:
        key = uuid.UUID(str(idea_id))
    except ValueError:
        return []
    with SessionLocal() as db:
        idea = db.get(DisciplineIdea, key)
        sources = idea.sources if idea and isinstance(idea.sources, list) else []
        return [str(source['note']) for source in sources if isinstance(source, dict) and source.get('note')]


def _session(chat_id):
    # Unlike the convenience registry, fail closed if persistence cannot be read.
    from .state import get_loaded_session, SESSIONS
    from .session_store import load_session
    session = get_loaded_session(chat_id)
    if session is None:
        session = load_session(chat_id)
        if session is not None:
            dict.__setitem__(SESSIONS, chat_id, session)
    return session or {}


def _persist(chat_id, session):
    from .session_store import save_session
    from .state import SESSIONS
    save_session(chat_id, session)
    SESSIONS[chat_id] = session


def reconcile(chat_id):
    session = _session(chat_id)
    with SessionLocal() as db:
        # Completion must survive leaving the chat and clearing its runtime flags.
        for idea in db.scalars(select(DisciplineIdea).where(
            DisciplineIdea.status.in_(['in_progress', 'paused']),
            DisciplineIdea.run_id.is_not(None),
        ).with_for_update()).all():
            if (session.get(KEY) == str(idea.id)
                    and session.get('generation_run_id') == idea.run_id
                    and session_is_busy(session)
                    and not session.get('social_descriptions_sent')):
                # An owner may be revising a previously approved run right now.
                continue
            try:
                run_id = uuid.UUID(idea.run_id)
            except (ValueError, TypeError):
                continue
            artifacts = db.scalars(select(GenerationArtifact).where(
                GenerationArtifact.run_id == run_id,
                GenerationArtifact.artifact_type.in_(
                    ['publication_copy_approved', 'final_build_status', empty_chair.MASTER_ARTIFACT]
                ),
            ).order_by(GenerationArtifact.created_at.desc())).all()
            chair_masters = [a for a in artifacts if a.artifact_type == empty_chair.MASTER_ARTIFACT]
            chair_languages = {a.language for a in chair_masters
                               if (a.payload_json or {}).get('subtitles_burned') is True
                               and (a.payload_json or {}).get('height') == empty_chair.FINAL_HEIGHT}
            chair_required = {
                language for a in chair_masters
                for language in ((a.payload_json or {}).get('required_languages') or ['ru'])
            }
            approved = any(a.artifact_type == 'publication_copy_approved' for a in artifacts)
            chair_complete = (idea.mode == empty_chair.MODE and approved and bool(chair_masters)
                              and chair_required <= chair_languages)
            builds = {}
            for artifact in artifacts:
                payload = artifact.payload_json or {}
                if artifact.artifact_type == 'final_build_status':
                    builds.setdefault((artifact.language, payload.get('variant')), payload.get('status'))
            if chair_complete or (approved and any(v == 'titled_subtitled_music' for _, v in builds) and all(
                status == 'success' for status in builds.values()
            )):
                idea.status = 'completed'
                idea.completed_at = datetime.now(timezone.utc)
        db.flush()
        if session.get(KEY) and session.get('state') not in {STATE, '', None}:
            accepted = db.get(DisciplineIdea, uuid.UUID(session[KEY]), with_for_update=True)
            if accepted and accepted.status in {'offered', 'ready', 'paused'}:
                accepted.status = 'in_progress'
                db.flush()
        row = db.scalars(select(DisciplineIdea).where(DisciplineIdea.status == 'in_progress')
                         .with_for_update()).first()
        if not row:
            db.commit()
            return
        if session.get(KEY) == str(row.id):
            row.run_id = str(session.get('generation_run_id') or row.run_id or '') or None
            boss_complete = (session.get('inner_boss_scene_workflow') or {}).get('stage') == 'done'
            if session.get('social_descriptions_sent') or boss_complete:
                row.status = 'completed'
                row.completed_at = datetime.now(timezone.utc)
            elif not session.get('state'):
                row.status = 'paused'
        else:
            row.status = 'paused'
        db.commit()


async def deliver(bot, chat_id, *, force=False, locked=False):
    if not locked:
        async with chat_lock(chat_id):
            return await deliver(bot, chat_id, force=force, locked=True)
    from .article_store import blocks_advertising
    from .discipline_modes import BOSS
    session = _session(chat_id)
    reconcile(chat_id)
    if session.get('state') == STATE and session.get(KEY):
        with SessionLocal() as db:
            previous = db.get(DisciplineIdea, uuid.UUID(session[KEY]))
            if previous is None or previous.status in {'pending', 'skipped', 'completed'}:
                _persist(chat_id, {})
                session = {}
    idea_id = claim_due(force=force)
    if not idea_id:
        if force:
            await bot.send_message(chat_id, 'В очереди нет новых идей. Сценарии можно добавить в админке.')
        return
    with SessionLocal() as db:
        row = db.get(DisciplineIdea, uuid.UUID(idea_id))
        status, cursor = row.status, row.delivery_index
        allow_detached = row.mode == BOSS
        chunks = card_messages(row)
    if status in {'in_progress', 'paused'}:
        if force:
            if status == 'in_progress' and session.get(KEY) == idea_id:
                if await _show_empty_chair_step(bot, chat_id, session):
                    return
                if await _show_story_start_menu(bot, chat_id, session):
                    return
                from .handlers.handlers_state_scene import keyboard_for_session_state
                await bot.send_message(chat_id, 'Продолжаем сохранённый этап.\n\n' + str(session.get('story_voiceover_text') or ''),
                                       reply_markup=keyboard_for_session_state(session))
            else:
                await bot.send_message(chat_id, 'Генерация приостановлена. Можно заново открыть исходный текст '
                                       'или отклонить идею. Прежние сохранённые результаты останутся в админке.',
                                       reply_markup=markup(idea_id, paused=True))
        return
    owns_offer = session.get(KEY) == idea_id and session.get('state') == STATE
    empty_start_menu = (
        force and session.get('state') == 'state_waiting_first_step_generate_text'
        and not session.get('generation_run_id') and not session.get('production')
    )
    busy = ((session_is_busy(session) and not owns_offer and not empty_start_menu)
            or blocks_advertising(chat_id))
    if busy and (force or not allow_detached):
        if force:
            await bot.send_message(chat_id, 'Идея сохранена. Сначала завершите текущую работу или отмените её.')
        return
    if status == 'offered' and (owns_offer or allow_detached) and not force:
        return
    if not owns_offer and not busy:
        _persist(chat_id, {'selected_project_key': 'discipline', 'state': STATE, KEY: idea_id})
    if force:
        cursor = 0
    for index in range(cursor, len(chunks)):
        await bot.send_message(chat_id, chunks[index])
        with SessionLocal() as db:
            row = db.get(DisciplineIdea, uuid.UUID(idea_id), with_for_update=True)
            if row is None or row.status not in {'ready', 'offered'}:
                return
            row.delivery_index = index + 1
            db.commit()
    invitation = ('Карточка сохранена. Когда освободится текущий проект, здесь можно открыть сценарий.'
                  if busy else 'Разберём эту идею? После выбора отдельно согласуем текст, озвучку и кадры.')
    await bot.send_message(chat_id, invitation, reply_markup=markup(idea_id))
    with SessionLocal() as db:
        row = db.get(DisciplineIdea, uuid.UUID(idea_id), with_for_update=True)
        if row is None or row.status not in {'ready', 'offered'}:
            return
        row.status = 'offered'
        row.offered_at = row.offered_at or datetime.now(timezone.utc)
        db.commit()


async def _show_story_start_menu(bot, chat_id, session):
    from types import SimpleNamespace
    from .handlers.handlers_state_start import (
        STATE_WAITING_GENERATION_MODE, STATE_WAITING_STORY_STYLE_CHOICE,
        _ask_generation_mode, _show_story_style_page,
    )

    state = session.get('state')
    if state not in {STATE_WAITING_GENERATION_MODE, STATE_WAITING_STORY_STYLE_CHOICE}:
        return False

    class MessageAdapter:
        async def reply_text(self, text, **kwargs):
            return await bot.send_message(chat_id, text, **kwargs)

        async def reply_photo(self, **kwargs):
            return await bot.send_photo(chat_id, **kwargs)

    update = SimpleNamespace(message=MessageAdapter())
    if state == STATE_WAITING_STORY_STYLE_CHOICE:
        await _show_story_style_page(update, session)
    else:
        await _ask_generation_mode(update, session)
    return True


async def _show_empty_chair_step(bot, chat_id, session):
    from types import SimpleNamespace
    from .handlers import empty_chair_workflow as workflow
    from .reference_generation import STATE_WAITING_REFERENCE_DESCRIPTION_APPROVAL

    step = {
        empty_chair.REVIEW_STATE: workflow.show_review,
        empty_chair.ENGLISH_STATE: workflow.show_english_review,
        empty_chair.AUDIO_STATE: workflow.ask_audio,
    }.get(session.get('state'))

    async def reply_text(text, **kwargs):
        return await bot.send_message(chat_id, text, **kwargs)

    message = SimpleNamespace(reply_text=reply_text)
    if step is not None:
        await step(message, session)
        return True
    if (session.get('discipline_narrative_mode') != empty_chair.MODE
            or session.get('state') != STATE_WAITING_REFERENCE_DESCRIPTION_APPROVAL):
        return False
    from .handlers.handlers_state_scene import _reference_description_markup
    from .reference_publication_copy import COPY_KEY, send_copy

    if session.get(COPY_KEY) and not session.get('reference_publication_copy_error'):
        await send_copy(SimpleNamespace(message=message), session)
        prompt = '«ОК» сохранит описания. Можно прислать «ФИДБЕК» или «ПЕРЕГЕНЕРИРОВАТЬ».'
    else:
        prompt = 'Чтобы получить описания, нажмите «ПЕРЕГЕНЕРИРОВАТЬ» или пришлите «ФИДБЕК».'
    await reply_text(prompt, reply_markup=_reference_description_markup())
    return True


def build_story_session(row, *, english=True):
    if row.mode == empty_chair.MODE:
        session = {KEY: str(row.id), 'story_title': row.title}
        empty_chair.initialize(session, row.script)
        return session
    from .discipline_modes import ARCHIVE, BOSS, DAY_STORY, LEARNING, MODE_KEY, SHORT_FORMATS
    from .directorial_notes import remember_notes
    from .handlers.handlers_state_start import STATE_WAITING_STORY_SCRIPT_APPROVAL
    creative_headings = ('Ведущий приём внимания\n', 'Операторское решение\n', 'Анимационное решение\n')
    creative = '\n\n'.join(block for block in (row.review_plan or '').split('\n\n')
                           if block.startswith(creative_headings))
    source = row.script + '\n(' + row.direction + ('\n' + creative if creative else '') + ')'
    if _needs_text_draft(row):
        source = f'{row.title}\n{row.problem}\n{row.hook}\n{row.direction}\n{row.payoff}'
        notes = [str(item.get('note', '')).strip() for item in (row.sources or []) if isinstance(item, dict)]
        if any(notes):
            source += '\nИсточники и заметки\n' + '\n'.join(filter(None, notes))
    session = {
        KEY: str(row.id), 'selected_project_key': 'discipline',
        'generation_mode': 'story', MODE_KEY: row.mode, 'discipline_intro_enabled': False,
        'story_visual_style': SHORT_FORMATS[row.mode].style_key,
        'story_english_requested': english, 'target_languages': ['ru'],
        'story_title': row.title, 'story_voiceover_text': row.script,
        'story_source_text': source, 'user_input': source, 'recipe_full_text': source,
        'selected_concept': row.title, 'selected_concept_name': row.title,
        'state': STATE_WAITING_STORY_SCRIPT_APPROVAL,
    }
    if row.mode == ARCHIVE:
        from .handlers.handlers_state_start import STATE_WAITING_GENERATION_MODE
        session.pop('story_visual_style', None)
        session['state'] = STATE_WAITING_GENERATION_MODE
        session['series_title_by_lang'] = {'ru': row.series, 'en': 'Stories of Imperfect Mistakes'}
        session['series_counter_by_lang'] = {'ru': f'История {row.episode}', 'en': f'Story {row.episode}'}
    if row.mode in {DAY_STORY, LEARNING}:
        from .story_generation import STATE_WAITING_STORY_STYLE_CHOICE
        session.pop('story_visual_style', None)
        session['state'] = STATE_WAITING_STORY_STYLE_CHOICE
        if row.mode == DAY_STORY and not row.script.strip():
            from .day_story_silent import SILENT_KEY
            session[SILENT_KEY] = True
            session['story_english_requested'] = False
    if row.mode == LITERARY:
        session['series_title_by_lang'] = {'ru': row.series, 'en': 'How the Character Acted'}
        session['series_counter_by_lang'] = {'ru': f'История {row.episode}', 'en': f'Story {row.episode}'}
    if row.mode == BOOK_IDEAS:
        session['series_title_by_lang'] = {'ru': row.series, 'en': 'Key Book Ideas in a Minute'}
    series = getattr(row, 'content_series', None)
    if series is not None:
        session['discipline_content_series_id'] = str(series.id)
        session['series_title_by_lang'] = {'ru': series.title_ru, 'en': series.title_en}
        if series.narrator_voice_id:
            session['series_voice_id'] = series.narrator_voice_id.strip()
            session['project_voice_id'] = session['series_voice_id']
    if row.mode == LEARNING:
        session.setdefault('series_title_by_lang', {'ru': row.series, 'en': 'Learning to Learn'})
        session['series_counter_by_lang'] = {'ru': f'Метод {row.episode}', 'en': f'Method {row.episode}'}
    if row.mode == BOSS:
        from .handlers.inner_boss_workflow import SCRIPT_HEADER, initialize
        if SCRIPT_HEADER.search(row.script):
            initialize(session, row.script)
            return session
    remember_notes(session, source)
    return session


async def handle(update, context):
    """Text entry only. Mutations use card-bound callback buttons."""
    chat_id = getattr(getattr(update, 'effective_chat', None), 'id', None)
    text = str(getattr(getattr(update, 'message', None), 'text', '') or '').strip()
    if not text or chat_id != owner_chat_id():
        return False
    session = _session(chat_id)
    if text == OPEN or text.split('@')[0] == '/discipline_queue':
        if session.get('state') == 'waiting_generation_mode' and not session.get('generation_run_id'):
            _persist(chat_id, {})
        await deliver(context.bot, chat_id, force=True, locked=True)
        return True
    if session.get('state') == STATE and not text.startswith('/'):
        await update.message.reply_text('Используйте кнопки под текущей карточкой.', reply_markup=markup(session.get(KEY)))
        return True
    return False


async def command(update, context):
    if getattr(getattr(update, 'effective_chat', None), 'id', None) != owner_chat_id():
        return
    async with chat_lock(update.effective_chat.id):
        await handle(update, context)


async def callback(update, context):
    query = update.callback_query
    chat_id = getattr(getattr(update, 'effective_chat', None), 'id', None)
    if chat_id != owner_chat_id() or query.from_user.id != chat_id:
        await query.answer('Доступ только владельцу.', show_alert=True)
        return
    await query.answer()
    try:
        prefix, action, raw_id = str(query.data).split(':')
        idea_id = uuid.UUID(raw_id)
    except (ValueError, TypeError):
        return
    if prefix != 'dq' or action not in {'a','r','s','l','m'}:
        return
    async with chat_lock(chat_id):
        session = _session(chat_id)
        reconcile(chat_id)
        with SessionLocal() as db:
            schedule = db.get(DisciplineQueueSchedule, 1, with_for_update=True)
            row = db.get(DisciplineIdea, idea_id, with_for_update=True)
            if not schedule or not row or row.status not in {'ready','offered','paused','deferred'}:
                await context.bot.send_message(chat_id, 'Эта карточка уже обработана. Откройте текущую очередь.')
                return
            own_offer = session.get(KEY) == str(idea_id) and session.get('state') == STATE
            from .article_store import blocks_advertising
            if (session_is_busy(session) and not own_offer) or blocks_advertising(chat_id):
                await context.bot.send_message(chat_id, 'Сначала завершите текущую работу или отмените её. Эта идея сохранена.')
                return
            if action == 's':
                row.status = 'skipped'
                following = _next(db)
                if following:
                    following.status = 'ready'
                db.commit()
                _persist(chat_id, {})
            elif action == 'm':
                if row.status == 'paused' or row.run_id:
                    await context.bot.send_message(chat_id, 'По этой идее уже начата генерация.')
                    return
                if not _move_to_middle(db, row):
                    await context.bot.send_message(chat_id, 'В очереди пока нет других идей. Эта карточка остаётся текущей.')
                    return
                db.commit()
                if own_offer:
                    _persist(chat_id, {})
                await context.bot.send_message(chat_id, 'Идея возвращена в очередь.')
            elif action == 'l':
                row.status = 'deferred'
                now = datetime.now(timezone.utc)
                while aware(schedule.next_run_at) <= now:
                    schedule.next_run_at = aware(schedule.next_run_at) + timedelta(days=2)
                db.commit()
                _persist(chat_id, {})
                await context.bot.send_message(chat_id, 'Идея отложена до следующей распаковки. '
                    'Чат свободен для другой работы. Вернуть раньше можно через «Очередь Дисциплины».')
                return
            else:
                if row.status == 'paused' and action != 'r':
                    await context.bot.send_message(chat_id, 'Выберите, как продолжить.', reply_markup=markup(str(idea_id), paused=True))
                    return
                story = build_story_session(row)
                if _needs_text_draft(row):
                    from .story_generation import archive_story_voiceover_version, generate_story_voiceover

                    # Preserve the offer through a failed provider call. Avoid holding DB locks while drafting.
                    source, mode = story['story_source_text'], row.mode
                    db.rollback()
                    try:
                        draft = await asyncio.to_thread(generate_story_voiceover, source, discipline_mode=mode)
                    except Exception:
                        logger.exception('discipline_queue.text_draft_failed idea=%s', idea_id)
                        await context.bot.send_message(chat_id, 'Не удалось подготовить текст. Можно повторить с этой карточки.',
                                                       reply_markup=markup(str(idea_id), paused=action == 'r'))
                        return
                    schedule = db.get(DisciplineQueueSchedule, 1, with_for_update=True)
                    row = db.get(DisciplineIdea, idea_id, with_for_update=True)
                    if not schedule or not row or row.status not in {'ready', 'offered', 'paused', 'deferred'}:
                        await context.bot.send_message(chat_id, 'Карточка изменилась. Откройте текущую очередь.')
                        return
                    story = build_story_session(row)
                    if not _needs_text_draft(row) or row.mode != mode or story['story_source_text'] != source:
                        await context.bot.send_message(chat_id, 'Карточка изменилась. Откройте текущую очередь.')
                        return
                    archive_story_voiceover_version(story, draft, stage='initial')
                    story['story_voiceover_text'] = draft['voiceover_text']
                _persist(chat_id, story)
                row.status = 'in_progress'
                db.commit()
        if action in {'s', 'm'}:
            await deliver(context.bot, chat_id, force=True, locked=True)
        else:
            if await _show_empty_chair_step(context.bot, chat_id, story):
                return
            from .handlers.inner_boss_workflow import STATE as BOSS_SCENE_STATE, announce
            if story["state"] == BOSS_SCENE_STATE:
                from types import SimpleNamespace

                async def reply_text(text, **kwargs):
                    return await context.bot.send_message(chat_id, text, **kwargs)

                await announce(SimpleNamespace(reply_text=reply_text), story)
                return
            if await _show_story_start_menu(context.bot, chat_id, story):
                return
            from .handlers.handlers_state_start import _story_script_approval_markup
            await context.bot.send_message(chat_id, 'Текст RU-озвучки\n\n' + story['story_voiceover_text'])
            await context.bot.send_message(chat_id, 'Проверьте текст. «ОК» создаст озвучку. '
                'Можно исправить текст обычными кнопками. После RU подготовим полный дословный EN-перевод '
                'и английскую озвучку. Публикация согласуется отдельно.',
                reply_markup=_story_script_approval_markup())


async def run_queue(bot):
    logger.info('discipline_queue.started cadence=2-days manual-approval=true')
    while True:
        try:
            chat_id = owner_chat_id()
            if chat_id is not None:
                await deliver(bot, chat_id)
        except Exception:
            logger.exception('discipline_queue.tick_failed')
        await asyncio.sleep(20)
