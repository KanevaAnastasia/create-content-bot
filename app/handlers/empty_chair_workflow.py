"""Connect the Empty Chair format to the existing manual Veo and audio steps."""

import asyncio
import json
import logging
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from telegram import ReplyKeyboardMarkup

from .. import empty_chair

logger = logging.getLogger(__name__)

ENGLISH_BUTTON = 'Английское Veo'
VEO_AUDIO_BUTTON = 'Собрать со звуком Veo'
DELIVERED_KEY = 'empty_chair_delivered_word_synced_languages'
CUTS_KEY = 'empty_chair_cuts_by_lang'
AUDIO_HINT = (
    'В монтаже каждая из трёх реплик обрывается внутри слова, и сразу появляется пустой стул. '
    'Если используете свою дорожку, синхронизируйте её с началом Veo-видео.'
)


def _english_text(text: str) -> str:
    lines = empty_chair.dialogue_lines(text)
    if any(not re.search(r'[a-z]', line, re.I) or re.search(r'[а-яё]', line, re.I) for line in lines):
        raise ValueError('Пришлите три реплики на английском, каждую с новой строки.')
    if not lines[-1].endswith(('…', '...')):
        raise ValueError('Закончите третью реплику обрывом внутри слова, например «I promi…».')
    return '\n'.join(lines)


def _translate_english(script: str) -> str:
    from ..llm_utils import TEXT_MODEL_PROFILE_SHORT, extract_json_object, gemini_generate_sync
    from ..writing_style import with_writing_style

    prompt = with_writing_style(
        'Translate these three Russian lines into natural conversational English for an eight-second video. '
        'Keep each line as a separate utterance, in order. Fit the dialogue to eight seconds with short pauses. '
        'Get to the same point in line three and interrupt it inside its closing word. End that one word with «…». '
        'Return a JSON object with a lines field containing exactly three strings.\n'
        + json.dumps(empty_chair.dialogue_lines(script), ensure_ascii=False)
    )
    lines = extract_json_object(gemini_generate_sync(prompt, model_profile=TEXT_MODEL_PROFILE_SHORT)).get('lines')
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
        raise ValueError('Перевод должен содержать три отдельные реплики.')
    return _english_text('\n'.join(lines))


async def show_english_review(message, session):
    english = session.get('story_voiceover_text_en')
    if not english:
        await message.reply_text('Пришлите три английские реплики Васи, каждую с новой строки.')
        return
    await message.reply_text(
        f'Английские реплики для отдельного Veo\n\n{english}\n\n'
        '«ОК» откроет английский промпт. Чтобы поправить перевод, пришлите три реплики заново.',
        reply_markup=ReplyKeyboardMarkup([['ОК']], resize_keyboard=True),
    )


async def begin_english(message, session):
    session['state'] = empty_chair.ENGLISH_STATE
    if not session.get('story_voiceover_text_en'):
        try:
            session['story_voiceover_text_en'] = await asyncio.to_thread(
                _translate_english, session['story_voiceover_text'],
            )
        except Exception:
            logger.exception('empty_chair.english_translation_failed')
    await show_english_review(message, session)


async def handle_english_review(update, session, text):
    from ..constants import STATE_WAITING_SCENE_MEDIA
    from ..scene_media_candidates import resolve_latest_approved_scene_video_for_final_build
    from .handlers_media_core import SCENE_MEDIA_SUBSTEP_VIDEO
    from .handlers_media_scene import _send_next_scene_media_step

    english = session.get('story_voiceover_text_en')
    if text.strip().casefold() not in {'ок', 'ok'}:
        try:
            session['story_voiceover_text_en'] = _english_text(text)
        except ValueError as exc:
            await update.message.reply_text(str(exc))
            return
        await show_english_review(update.message, session)
        return
    if not english:
        await show_english_review(update.message, session)
        return
    scene = session['production']['json_plan'][0]
    if not resolve_latest_approved_scene_video_for_final_build(scene, 'ru'):
        await update.message.reply_text('Сначала утвердите русский клип Veo.')
        return
    prompt = empty_chair.speaking_prompt(english, 'en')
    scene['speech_by_lang']['en'] = english
    scene['video_prompt_by_lang']['en'] = prompt
    scene.setdefault('video_prompt_raw_by_lang', {})['en'] = True
    session.update(
        state=STATE_WAITING_SCENE_MEDIA, target_languages=['ru', 'en'], story_english_requested=True,
        image_scene_index=0, scene_media_language_index=1, scene_media_substep=SCENE_MEDIA_SUBSTEP_VIDEO,
        scenes_plan=[dict(scene)],
    )
    await _send_next_scene_media_step(update, session)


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
        bilingual = 'en' in session.get('target_languages', [])
        button = VEO_AUDIO_BUTTON if bilingual else ENGLISH_BUTTON
        note = ('Можно собрать RU и EN с голосом из Veo или прислать свою дорожку для русской версии.'
                if bilingual else 'Можно открыть отдельный английский Veo или прислать свою дорожку для русского ролика.')
        await message.reply_text(note + '\n\n' + AUDIO_HINT, reply_markup=ReplyKeyboardMarkup([[button]], resize_keyboard=True))


async def after_video(update, session):
    if 'en' in session.get('target_languages', []):
        await ask_audio(update.message, session)
    else:
        await begin_english(update.message, session)


async def handle_audio_text(update, session, text):
    command = text.strip().casefold()
    english = 'en' in session.get('target_languages', [])
    manual = re.fullmatch(r'склейки\s+(ru|en)\s*:\s*(.+)', command)
    if manual:
        language, value = manual.groups()
        pattern = r'\s*(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)\s*'
        spans = [re.fullmatch(pattern, item) for item in value.split(',')]
        if language not in (session.get('target_languages') or ['ru']) or len(spans) != 3 or not all(spans):
            await update.message.reply_text('Укажите три интервала в секундах. Пример «Склейки RU: 0.1–2.05, 2.4–4.12, 4.6–6.45».')
            return
        session.setdefault(CUTS_KEY, {})[language] = [tuple(map(float, span.groups())) for span in spans]
        await update.message.reply_text(f'Три интервала {language.upper()} сохранены. Нажмите «{VEO_AUDIO_BUTTON}».')
        return
    if command.startswith('фраза en:') and not english:
        try:
            session['story_voiceover_text_en'] = _english_text(text.split(':', 1)[1])
        except ValueError as exc:
            await update.message.reply_text(str(exc))
            return
        await begin_english(update.message, session)
    elif command == ENGLISH_BUTTON.casefold() and not english:
        await begin_english(update.message, session)
    elif command == VEO_AUDIO_BUTTON.casefold() and empty_chair.EFFECT.is_file():
        await _assemble(update, session)
    else:
        await ask_audio(update.message, session)


async def handle_audio(update, session, audio: bytes | None):
    if not audio:
        await update.message.reply_text('Пришлите дорожку аудиофайлом.')
        return
    if empty_chair.EFFECT.is_file():
        await _assemble(update, session, russian_voice=audio)
        return
    try:
        with TemporaryDirectory() as temp_dir:
            track = Path(temp_dir) / 'upload'
            track.write_bytes(audio)
            await asyncio.to_thread(empty_chair.save_effect, track, empty_chair.EFFECT)
    except Exception:
        logger.exception('empty_chair.effect_failed')
        await update.message.reply_text('Не удалось прочитать звук склейки. Можно отправить файл повторно.')
        return
    await ask_audio(update.message, session)


async def send_master(message, output: Path, language: str):
    from .handlers_state_media import _safe_send

    async def send():
        with output.open('rb') as video:
            return await message.reply_document(
                document=video, caption=f'Пустой стул · {language.upper()} · 4K · субтитры по словам', write_timeout=120,
            )

    return await _safe_send(send, label=f'empty_chair_4k_{language}')


async def finish_delivery(update, session, outputs):
    from ..artifact_store import file_uri, persist_generation_artifact, persist_post_production_artifacts
    from ..post_production import STORY_WORD_SYNC_STYLE_VERSION
    from ..session_store import save_session_if_possible
    from .handlers_state_media import _start_reference_description_approval

    languages = session.get('target_languages') or ['ru']
    if set(outputs) != set(languages) or any(
        set(builds) != set(empty_chair.FINAL_VARIANT_LABELS) or not all(path.is_file() for path in builds.values())
        for builds in outputs.values()
    ):
        raise ValueError('Не все финальные версии готовы.')
    renders = {}
    for language, builds in outputs.items():
        renders[language] = {}
        for variant, path in builds.items():
            finished = variant == 'subtitled_music'
            payload = {
                'video_path': str(path), 'label': empty_chair.FINAL_VARIANT_LABELS[variant],
                'width': 1080 if variant == 'clean' else empty_chair.FINAL_WIDTH,
                'height': 1920 if variant == 'clean' else empty_chair.FINAL_HEIGHT,
            }
            if finished:
                payload.update(subtitles_burned=True, subtitle_style=STORY_WORD_SYNC_STYLE_VERSION)
            renders[language][variant] = payload
    if not persist_post_production_artifacts(session, {'renders_by_language': renders}, archive=False):
        raise RuntimeError('Empty Chair final builds could not be indexed')

    delivered = session.setdefault(DELIVERED_KEY, [])
    chat_id = update.effective_chat.id
    for language, builds in outputs.items():
        output = builds['subtitled_music']
        if not persist_generation_artifact(
            session, artifact_type=empty_chair.MASTER_ARTIFACT, label='Пустой стул · 4K с субтитрами',
            uri=file_uri(output), scene_idx=0, language=language, mime_type='video/mp4',
            payload={'required_languages': languages, 'subtitles_burned': True,
                     'subtitle_style': STORY_WORD_SYNC_STYLE_VERSION,
                     'width': empty_chair.FINAL_WIDTH, 'height': empty_chair.FINAL_HEIGHT},
        ):
            raise RuntimeError('Empty Chair master could not be indexed')
        if language not in delivered:
            await send_master(update.message, output, language)
            delivered.append(language)
            save_session_if_possible(chat_id, session)
    await _start_reference_description_approval(update, session)
    save_session_if_possible(chat_id, session)


async def _assemble(update, session, *, russian_voice=None):
    from ..scene_media_candidates import resolve_latest_approved_scene_video_for_final_build, video_candidate_bytes
    from ..empty_chair_alignment import timed_dialogue_for_media

    languages = session.get('target_languages') or ['ru']
    delivered = session.setdefault(DELIVERED_KEY, [])
    outputs = {}
    try:
        with TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            voice = None
            if russian_voice is not None:
                voice = temp / 'upload'
                voice.write_bytes(russian_voice)
            scene = session['production']['json_plan'][0]
            for language in languages:
                builds = empty_chair.final_build_paths(empty_chair.OUTPUT / session['generation_run_id'], language)
                outputs[language] = builds
                if language in delivered and all(path.is_file() for path in builds.values()):
                    continue
                candidate = resolve_latest_approved_scene_video_for_final_build(scene, language)
                video = video_candidate_bytes(candidate)
                if not video:
                    raise ValueError(f'Не удалось открыть утверждённый клип Veo {language.upper()}.')
                clip = temp / f'{language}.mp4'
                clip.write_bytes(video)
                source_voice = voice if language == 'ru' else None
                spans = (session.get(CUTS_KEY) or {}).get(language) if source_voice is None else None
                script_key = 'story_voiceover_text' if language == 'ru' else 'story_voiceover_text_en'
                script = session[script_key]
                try:
                    spans, timings = await asyncio.to_thread(
                        timed_dialogue_for_media, source_voice or clip, language, script, phrase_spans=spans,
                    )
                except ValueError as exc:
                    await update.message.reply_text(
                        f'{exc} Можно задать три интервала для исходного аудио Veo. '
                        f'Пример «Склейки {language.upper()}: 0.1–2.05, 2.4–4.12, 4.6–6.45».'
                    )
                    return
                clean = builds['clean']
                await asyncio.to_thread(
                    empty_chair.render_master, clip, source_voice, empty_chair.EFFECT, empty_chair.END_FRAME,
                    clean, phrase_spans=spans,
                )
                await asyncio.to_thread(
                    empty_chair.render_delivery_master, clean, builds['subtitled_music'], word_timings=timings,
                    phrase_spans=spans, effect=empty_chair.EFFECT, upscaled_output=builds['upscaled_4k'],
                )
        await finish_delivery(update, session, outputs)
    except ValueError as exc:
        await update.message.reply_text(str(exc))
    except Exception:
        logger.exception('empty_chair.audio_failed')
        await update.message.reply_text('Не удалось обработать дорожку. Можно отправить аудиофайл повторно.')
