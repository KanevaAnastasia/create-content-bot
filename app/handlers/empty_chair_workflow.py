"""Connect the Empty Chair format to the existing manual Veo and audio steps."""

import asyncio
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from telegram import ReplyKeyboardMarkup

from .. import empty_chair

logger = logging.getLogger(__name__)

AUDIO_HINT = (
    'Пришлите новую дорожку речи, синхронизированную с началом Veo-видео. '
    'Обрежьте запись внутри последнего слова. На этом же кадре Вася исчезнет.'
)


async def show_review(message, session):
    script = session.get('story_voiceover_text')
    try:
        empty_chair.dialogue_lines(script or '')
    except ValueError:
        await message.reply_text('«Пустой стул». Пришлите три короткие реплики Васи, каждую с новой строки.')
        return
    await message.reply_text(
        f'Проверьте три реплики Васи\n\n{script}\n\n'
        '«ОК» откроет промпт Veo. Для правки пришлите все три реплики заново.',
        reply_markup=ReplyKeyboardMarkup([['ОК']], resize_keyboard=True),
    )


async def handle_review(update, session, text):
    from ..constants import STATE_WAITING_SCENE_MEDIA
    from ..generation_store import ensure_generation_run_for_session
    from ..scene_media_candidates import mark_image_candidate_approved, register_image_candidate
    from ..scene_media_store import persist_image_candidate
    from .handlers_media_core import SCENE_MEDIA_SUBSTEP_VIDEO
    from .handlers_media_scene import _send_next_scene_media_step

    script = session.get('story_voiceover_text', '')
    if not script or text.strip().casefold() not in {'ок', 'ok'}:
        try:
            empty_chair.dialogue_lines(text)
        except ValueError as exc:
            await update.message.reply_text(str(exc))
            return
        session['story_voiceover_text'] = text.strip()
        await show_review(update.message, session)
        return
    try:
        scene = empty_chair.speaking_scene(script)
        opening = empty_chair.START_FRAME.read_bytes()
    except (ValueError, OSError) as exc:
        await update.message.reply_text(str(exc))
        return
    candidate = register_image_candidate(scene, kind='start', image_bytes=opening)
    mark_image_candidate_approved(scene, candidate['candidate_id'])
    session.update(
        production={'json_plan': [scene]}, scenes_plan=[dict(scene)], recipe_full_text=script,
        image_scene_index=0, scene_media_language_index=0, scene_media_substep=SCENE_MEDIA_SUBSTEP_VIDEO,
        selected_concept=session.get('story_title') or empty_chair.LABEL,
    )
    ensure_generation_run_for_session(session)
    persist_image_candidate(session, scene_idx=0, candidate=candidate)
    session['state'] = STATE_WAITING_SCENE_MEDIA
    from ..discipline_queue import KEY as QUEUE_KEY, reconcile
    if session.get(QUEUE_KEY):
        reconcile(update.effective_chat.id)
    await _send_next_scene_media_step(update, session)


async def ask_audio(message, session):
    session['state'] = empty_chair.AUDIO_STATE
    if not empty_chair.EFFECT.is_file():
        await message.reply_text(
            'Veo-видео утверждено. Пришлите короткий звук склейки из референса отдельным аудиофайлом. '
            'Сохраню его один раз для всех выпусков этого режима.'
        )
    else:
        await message.reply_text(AUDIO_HINT)


async def handle_audio(update, session, audio: bytes | None):
    from ..artifact_store import file_uri, persist_generation_artifact
    from ..generation_store import mark_generation_run_ready
    from ..scene_media_candidates import selected_video_bytes_for_production
    from .handlers_state_media import _safe_reply_video

    if not audio:
        await update.message.reply_text('Пришлите дорожку аудиофайлом.')
        return
    try:
        with TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            track = temp / 'upload'
            track.write_bytes(audio)
            if not empty_chair.EFFECT.is_file():
                await asyncio.to_thread(empty_chair.save_effect, track, empty_chair.EFFECT)
                await update.message.reply_text('Звук склейки сохранён для всех выпусков. ' + AUDIO_HINT)
                return
            scene = session['production']['json_plan'][0]
            video = selected_video_bytes_for_production(scene, 'ru')
            if not video:
                await update.message.reply_text('Не удалось открыть утверждённый клип Veo.')
                return
            clip = temp / 'veo.mp4'
            clip.write_bytes(video)
            output = empty_chair.OUTPUT / session['generation_run_id'] / 'final.mp4'
            await asyncio.to_thread(
                empty_chair.render_master, clip, track, empty_chair.EFFECT, empty_chair.END_FRAME, output,
            )
        await _safe_reply_video(update.message, video=output.read_bytes(), caption='Пустой стул · финал')
        artifact_id = persist_generation_artifact(
            session, artifact_type=empty_chair.MASTER_ARTIFACT, label=empty_chair.LABEL,
            uri=file_uri(output), scene_idx=0, language='ru', mime_type='video/mp4',
        )
        if not artifact_id:
            raise RuntimeError('Empty Chair master could not be indexed')
        session['state'] = ''
        mark_generation_run_ready(session, status='ready_for_production')
    except ValueError as exc:
        await update.message.reply_text(str(exc))
    except Exception:
        logger.exception('empty_chair.audio_failed')
        await update.message.reply_text('Не удалось обработать дорожку. Можно отправить аудиофайл повторно.')
