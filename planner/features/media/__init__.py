
from __future__ import annotations

from typing import TYPE_CHECKING

from planner.features.base import Feature, Route
from planner.features.media import docs, longform, sheets, vision
from planner.features.media.files import TOO_BIG, FileRef, caption_fallback, reply
from planner.features.media.transcribe import Transcriber, shutdown_executor
from planner.features.media.voice import handle_voice
from planner.topics import CHAT_ROLES, IGNORED_ROLES, NO_LLM_ROLES

if TYPE_CHECKING:
    from aiogram import Router

    from planner.context import AppContext
    from planner.models import IncomingMessage


CHAT_HINT = ("Файлы в чате с ботом в план не попадают: кидай их в summary или itmo, а сюда — "
             "вопросы текстом или голосом.")


class MediaFeature(Feature):
    name = "media"
    priority = 20

    def __init__(self, transcriber: Transcriber | None = None) -> None:
        self.transcriber = transcriber

    def router(self) -> Router:
        from planner.features.media.handlers import build_router

        return build_router(self)

    def help(self) -> list[str]:
        return [
            "…",
            "…",
            "Длинная запись (голосовое, аудио, видео до 20 МБ и 60 мин) в «бот» — расшифровка .txt и выжимка",
        ]

    async def on_startup(self, ctx: AppContext) -> None:
        await ctx.db.apply_schema(docs.SCHEMA + sheets.SCHEMA)

    async def on_shutdown(self, ctx: AppContext) -> None:
        await longform.cancel_jobs(ctx)
        shutdown_executor(ctx)

    async def pre_intake(self, ctx: AppContext, msg: IncomingMessage) -> Route | None:
        if msg.topic in NO_LLM_ROLES:
            await docs.index_text(ctx, msg)
        return None

    async def handle(self, ctx: AppContext, msg: IncomingMessage, file: FileRef) -> None:
        """One media message. msg.text is the caption; msg.kind is voice, video_note, photo or doc."""
        if msg.topic in IGNORED_ROLES:
            return
        if msg.topic in NO_LLM_ROLES:
            await docs.index_file(ctx, msg, file)
            return
        if msg.topic in CHAT_ROLES and longform.wants(file):
            await longform.start(ctx, msg, file, self.transcriber)  # .txt with [mm:ss] + a summary, in the background
            return
        if file.kind in ("voice", "video_note"):
            # A plan topic: the intake runs the other features' hooks; the chat with the bot: the chat path.
            await handle_voice(ctx, msg, file, self.transcriber)
            return
        if msg.topic in CHAT_ROLES:
            await reply(ctx, msg, CHAT_HINT)
            return
        if file.too_big:
            await reply(ctx, msg, TOO_BIG)
            await caption_fallback(ctx, msg)
            return
        if file.is_xlsx:
            await sheets.handle_xlsx(ctx, msg, file)
        elif file.is_pdf or file.is_image:
            msg, taken = await ctx.intake.route(msg, skip=self)
            if not taken:
                await vision.handle_file(ctx, msg, file)
            elif msg.topic in NO_LLM_ROLES:
                await docs.index_file(ctx, msg, file)
        else:
            await caption_fallback(ctx, msg)  # a file type we do not read: its caption is still a normal message

    async def button(self, ctx: AppContext, action: str, target: int, *, chat_id: int, msg_id: int,
                     arg: str | None = None) -> str:
        if action in ("close", "keep"):
            return await vision.close_answer(ctx, target, close=action == "close", chat_id=chat_id, msg_id=msg_id,
                                             stage=arg)
        if action in ("xlsx_ok", "xlsx_no"):
            return await sheets.decide_batch(ctx, target, accept=action == "xlsx_ok")
        return "Неизвестная кнопка"


feature = MediaFeature()

__all__ = ["FileRef", "MediaFeature", "Transcriber", "feature"]
