"""Media inputs: voice and video notes, photos/screenshots/PDF, xlsx, forwards.

Routing of one media message (MediaFeature.handle):
- docs topic: not touched at all (no download, no LLM, no index);
- voice / video note: local faster-whisper -> transcript -> dispatch_text, like typed text (in the chat with the
  bot: the chat path, like a typed question);
- a long record (voice over 3 min, audio, video) in the chat with the bot: a background transcript job (longform);
- xlsx: the table goes through the text intake (its rows are lines);
- photo / image / PDF: Claude reads the file, the caption outranks it -> cards + "close this item?"; in the chat
  with the bot (asks_capture) the items are recorded like news, with a receipt and «Не то»;
- an album (media_group_id): the parts are collected for ~1.5 s, 2-3 photos/PDFs go to one parse under the
  album caption with one answer (handle_album); other albums are handled part by part.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING

from planner.features.base import Feature, ctx_state
from planner.features.media import gate, longform, sheets, vision
from planner.features.media.albums import ALBUM_WAIT, AlbumBuffer
from planner.features.media.files import TOO_BIG, FileRef, caption_fallback, chat_caption, reply
from planner.features.media.transcribe import Transcriber, shutdown_executor
from planner.features.media.voice import handle_voice
from planner.lifecycle import STOPPING
from planner.services import capture, capture_edits, hints
from planner.topics import CHAT_ROLES, IGNORED_ROLES, NO_LLM_ROLES, reads

if TYPE_CHECKING:
    from aiogram import Router

    from planner.context import AppContext
    from planner.models import IncomingMessage


CHAT_HINT = ("Файлы в чате с ботом в план не попадают: кидай их в summary или itmo, а сюда — "
             "вопросы текстом или голосом.")
FILES_HINT = "Отсюда в план беру фото и PDF. Таблицы и другие файлы кидай в summary или itmo."
# Another person's /help: what he may send; voice and records are not read for him
GUEST_HELP = "Фото, PDF и xlsx — кидай сюда, запишу в план"
# A hint by occasion (a guest's): a timetable typed by hand, three lines «пн 10:00 матан»
# or the word itself, from one who has no classes and never sent a file
SCHEDULE_HINT = "<i>Расписание можно фото или PDF — разложу пары сам.</i>"
SCHEDULE_KEY = "state:hint:media.schedule"
# «Ещё не пробовал»; no study word («пары»): a guest who said no to study hears none (test_scenario_non_student)
SCHEDULE_LABEL = "Фото или PDF расписания — разложу сам"
TIMETABLE_LINE = re.compile(r"^\s*(?:пн|вт|ср|чт|пт|сб|вс|понедельник|вторник|сред[аы]|четверг|пятниц[аы]|суббот[аы]|"
                            r"воскресенье)\b[\s,.:–-]*\d{1,2}[:.]\d{2}\s*\S", re.I | re.M)


async def typed_timetable(ctx: AppContext, event: hints.Occasion) -> bool:
    if event.kind != "text":
        return False
    if len(TIMETABLE_LINE.findall(event.text)) < 3 and "расписани" not in event.text.lower():
        return False
    return not await sent_schedule(ctx)


async def sent_schedule(ctx: AppContext) -> bool:
    """He has classes or has sent a photo or a file: the schedule by photo is tried."""
    if await ctx.kv.get("classes"):
        return True
    return bool(await ctx.db.fetchval("SELECT 1 FROM messages WHERE kind IN ('photo', 'doc') LIMIT 1"))


class MediaFeature(Feature):
    name = "media"
    priority = 20

    def __init__(self, transcriber: Transcriber | None = None, album_wait: float = ALBUM_WAIT) -> None:
        """transcriber: injected in tests; by default faster-whisper is loaded on the first voice message (and kept
        in ctx.extras). album_wait: how long the parts of an album are collected."""
        self.transcriber = transcriber
        self.album_wait = album_wait

    def albums(self, ctx: AppContext) -> AlbumBuffer:
        """This context's album parts being collected."""
        return ctx_state(ctx, "media.albums", lambda: AlbumBuffer(self.album_wait))

    def router(self) -> Router:
        from planner.features.media.handlers import build_router

        return build_router(self)

    def help(self) -> list[str]:
        return [
            "Голосовые, кружки, фото, PDF и xlsx разбираются в карточки; топик docs бот не трогает",
            "Длинная запись (голосовое, аудио, видео до 20 МБ и 60 мин) в «бот» — расшифровка .txt и выжимка",
            "Фото или PDF расписания, ссылок на пары, страницы курса — пары, ссылки и дедлайны учёбы одним «Да»",
        ]

    async def guest_help(self, ctx: AppContext) -> list[str]:
        return [GUEST_HELP]

    @staticmethod
    def takes_from_guest(file: FileRef) -> bool:
        """Another person's file this feature reads: a photo, an image, a PDF or an xlsx under the size limit is
        his; a voice message, a record or another file is not (no transcripts for him)."""
        return not file.is_recording and (file.is_image or file.is_pdf or file.is_xlsx)

    async def on_startup(self, ctx: AppContext) -> None:
        await ctx.db.apply_schema(sheets.SCHEMA)
        ctx.extras[capture_edits.FILE_AGAIN] = vision.read_again  # «проверь ещё раз» under a file's answer
        ctx.study_file = vision.study_file  # a file of the Mini App's «Учёба» screen (webapp/upload)
        ctx.discover.append(hints.Discover(SCHEDULE_KEY, SCHEDULE_HINT, "receipt", trigger=typed_timetable,
                                           guests=True, label=SCHEDULE_LABEL, tried=sent_schedule))
        if ctx.runs_instance:  # one gate for everybody: a person who leaves does not close it
            ctx.extras.setdefault(STOPPING, []).append(lambda: vision.GATE.close())

    async def on_shutdown(self, ctx: AppContext) -> None:
        self.albums(ctx).cancel()
        await longform.cancel_jobs(ctx)
        shutdown_executor(ctx)
        if ctx.runs_instance:  # closed only for the time of the shutdown: the next start in this process reads files
            vision.GATE = gate.Gate()

    async def handle(self, ctx: AppContext, msg: IncomingMessage, file: FileRef) -> None:
        """One media message. msg.text is the caption; msg.kind is voice, video_note, photo or doc."""
        if msg.topic in IGNORED_ROLES or msg.topic in NO_LLM_ROLES or not reads(msg.topic):
            return  # docs: the bot has no access at all (no download, no LLM, no index); it, work...: not read
        if msg.topic in CHAT_ROLES and longform.wants(file):
            await longform.start(ctx, msg, file, self.transcriber)  # .txt with [mm:ss] + a summary, in the background
            return
        if file.kind in ("voice", "video_note"):
            # A plan topic: the intake runs the other features' hooks; the chat with the bot: the chat path.
            await handle_voice(ctx, msg, file, self.transcriber)
            return
        if msg.topic in CHAT_ROLES:
            await self._chat_files(ctx, msg, [file])
            return
        if file.too_big:
            await reply(ctx, msg, TOO_BIG)
            await caption_fallback(ctx, msg)
            return
        if file.is_xlsx:
            await sheets.handle_xlsx(ctx, msg, file)  # the table goes through the text intake
        elif file.is_pdf or file.is_image:
            # Photos and PDFs skip the text intake: the other features see them here.
            msg, taken = await ctx.intake.route(msg, skip=self)
            if not taken and msg.topic not in NO_LLM_ROLES and reads(msg.topic):
                await vision.handle_file(ctx, msg, file)
        else:
            await caption_fallback(ctx, msg)  # a file type we do not read: its caption is still a normal message

    async def handle_album(self, ctx: AppContext, parts: list[tuple[IncomingMessage, FileRef]]) -> None:
        """The parts of one album, as handle() gets them. Photos and PDFs go to the model together under the
        album's one caption and get one answer; anything else is handled part by part."""
        parts = sorted(parts, key=lambda p: p[0].msg_id)
        first = parts[0][0]
        if first.topic in IGNORED_ROLES or first.topic in NO_LLM_ROLES or not reads(first.topic):
            return
        if len(parts) > 1 and all((f.is_image or f.is_pdf) and not f.too_big for _, f in parts):
            caption = next((m.text for m, _ in parts if m.text.strip()), "")
            msg = replace(first, text=caption)
            for other, _ in parts[1:]:
                await ctx.messages.upsert(other)
            if first.topic in CHAT_ROLES:
                await self._chat_files(ctx, msg, [f for _, f in parts])  # one receipt for the whole album
                return
            msg, taken = await ctx.intake.route(msg, skip=self)
            if not taken and msg.topic not in NO_LLM_ROLES and reads(msg.topic):
                await vision.handle_files(ctx, msg, [f for _, f in parts])
            return
        for msg, file in parts:
            await self.handle(ctx, msg, file)

    async def _chat_files(self, ctx: AppContext, msg: IncomingMessage, files: list[FileRef]) -> None:
        """Photos and PDFs sent to the chat with the bot are recorded like news (asks_capture): the topic from the
        caption, else the file's model guesses it from summary; the answer is a receipt with «Не то». Other files
        (tables, archives) are not read there, but their caption is a message of the chat; capture off: the old
        hint."""
        if not await capture.enabled(ctx):
            await reply(ctx, msg, CHAT_HINT)
            await chat_caption(ctx, msg)  # capture off: the file is not read, the caption is still his message
            return
        if not ctx.forum and len(files) == 1 and files[0].is_xlsx and not files[0].too_big:
            await sheets.chat_xlsx(ctx, msg, files[0])  # no summary or itmo to send it to: the table is his message
            return
        if not all(f.is_image or f.is_pdf for f in files):
            if msg.text.strip():  # the file is not read, its caption is news like any text here
                await chat_caption(ctx, msg)
            else:
                await reply(ctx, msg, FILES_HINT)
            return
        if any(f.too_big for f in files):
            await reply(ctx, msg, TOO_BIG)
            await chat_caption(ctx, msg)  # not a plan line, but a message of the chat
            return
        topic = capture.caption_topic(msg.text) or capture.DEFAULT_ROLE
        await vision.handle_files(ctx, replace(msg, topic=topic), files, chat_role=msg.topic)

    async def button(self, ctx: AppContext, action: str, target: int, *, chat_id: int, msg_id: int,
                     arg: str | None = None) -> str:
        """m:close|keep:<item_id>[:<stage>]. Returns the toast text."""
        if action in ("close", "keep"):
            return await vision.close_answer(ctx, target, close=action == "close", chat_id=chat_id, msg_id=msg_id,
                                             stage=arg)
        return "Неизвестная кнопка"


feature = MediaFeature()

__all__ = ["FileRef", "MediaFeature", "Transcriber", "feature"]
