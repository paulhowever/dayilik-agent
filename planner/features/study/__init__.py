
from __future__ import annotations

import hashlib
from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from planner.features.base import Feature
from planner.features.group import pairs, relay
from planner.features.group.layer import STUDY_LAYER, StudyLayer
from planner.services.agenda import local_day
from planner.settings import SettingSpec
from planner.text.agenda_lines import lesson_line

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import Item

NO_LAYER = "…"


def _words(value: Any) -> list[str]:
    raw = value if isinstance(value, list) else str(value or "").replace(",", " ").split()
    return [str(v).strip().lower() for v in raw if str(v).strip()]


def _squeeze(text: str) -> str:
    return " ".join(text.lower().split())


async def _not_main(_event: object, ctx: AppContext) -> bool:
    return not ctx.is_main


def layer(ctx: AppContext) -> StudyLayer | None:
    found = ctx.extras.get(STUDY_LAYER)
    if not isinstance(found, StudyLayer) or ctx.is_main or not found.ready(ctx.clock.today()):
        return None
    return found


async def hidden(ctx: AppContext, item: Item) -> bool:
    title = " ".join(item.title.split()).lower()
    return any(w in title for w in await ctx.kv.get("study_hide") or [])


def subject_key(subject: str) -> str:
    return hashlib.sha256(subject.encode()).hexdigest()[:10]


async def lessons(ctx: AppContext, day: date) -> list[Item]:
    source = layer(ctx)
    return [i for i in await source.lessons(day) if not await hidden(ctx, i)] if source else []


async def work(ctx: AppContext) -> list[Item]:
    source = layer(ctx)
    return await source.work() if source else []


async def morning_section(ctx: AppContext, day: date, shown: frozenset[int]) -> str | None:
    """His classes of the day and the group's study work due today or tomorrow; None on a day with neither."""
    lines = [lesson_line(ctx.clock, i) for i in await lessons(ctx, day)]
    lines += [relay.line(ctx, i) for i in await work(ctx)
              if i.start_at is not None and day <= local_day(ctx, i.start_at) <= day + timedelta(days=1)]
    if not lines:
        return None
    return "🎓 <b>Учёба</b>\n" + "\n".join(lines)


async def hide_text(ctx: AppContext, args: str) -> str:
    words = list(await ctx.kv.get("study_hide") or [])
    new = [w for w in _words(args) if w not in words]
    if new:
        words += new
        await ctx.kv.set("study_hide", words)
    source = layer(ctx)
    subjects = await source.subjects() if source else []
    shown = ", ".join(escape(s) for s in subjects if not any(w in s.lower() for w in words)) or "—"
    hidden_now = ", ".join(escape(w) for w in words) or "ничего"
    return (f"Скрыто: {hidden_now}\nВидно: {shown}\n\n<i>/hide англ — скрыть пары со словом, "
            "/unhide англ — вернуть</i>")


async def hide_buttons(ctx: AppContext) -> InlineKeyboardMarkup | None:
    """«скрыть <предмет>» for each subject still shown (st:h:<subject_key>)."""
    source = layer(ctx)
    subjects = await source.subjects() if source else []
    words = list(await ctx.kv.get("study_hide") or [])
    rows = [[InlineKeyboardButton(text=f"скрыть {s[:40]}", callback_data=f"st:h:{subject_key(s)}")]
            for s in subjects if not any(w in s.lower() for w in words)]
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def onboarding(ctx: AppContext) -> None:
    if layer(ctx) is None:
        return
    await ctx.tg.send(await hide_text(ctx, ""), chat_id=ctx.owner.dm_chat, kb=await hide_buttons(ctx))


async def unhide_text(ctx: AppContext, args: str) -> str:
    gone = {_squeeze(w) for w in _words(args)} | {_squeeze(args)}  # a word, or a whole subject a button hid
    await ctx.kv.set("study_hide", [w for w in await ctx.kv.get("study_hide") or [] if _squeeze(w) not in gone])
    return await hide_text(ctx, "")


class StudyFeature(Feature):
    name = "study"

    def settings(self) -> list[SettingSpec]:
        return [SettingSpec("study_hide", [], _words, doc="пары с этими словами не показывать (свои предметы)")]

    def help(self) -> list[str]:
        return ["/pairs [завтра|неделя] — пары группы; /day — сегодня и завтра; /dd — дедлайны по учёбе",
                "/hide <слово> и /unhide <слово> — скрыть или вернуть пары со словом (английский, физра)"]

    def router(self) -> Router:
        router = Router(name="study")
        router.message.filter(F.chat.type == "private", _not_main)
        router.callback_query.filter(_not_main)

        @router.message(Command("pairs", "пары"))
        async def _pairs(message: Message, command: CommandObject, ctx: AppContext) -> None:
            if layer(ctx) is None:
                await message.reply(NO_LAYER)
                return
            await message.reply(await pairs.pairs_text(ctx, command.args or "", lessons=lambda d: lessons(ctx, d)))

        @router.message(Command("day", "день"))
        async def _day(message: Message, command: CommandObject, ctx: AppContext) -> None:
            if layer(ctx) is None:
                await message.reply(NO_LAYER)
                return
            await message.reply(await pairs.day_text(ctx, command.args or "", lessons=lambda d: lessons(ctx, d),
                                                     work=lambda: work(ctx)))

        @router.message(Command("dd", "дд"))
        async def _dd(message: Message, command: CommandObject, ctx: AppContext) -> None:
            if layer(ctx) is None:
                await message.reply(NO_LAYER)
                return
            await message.reply(await pairs.dd_text(ctx, command.args or "", work=lambda: work(ctx),
                                                    lessons=lambda d: lessons(ctx, d)))

        @router.message(Command("hide"))
        async def _hide(message: Message, command: CommandObject, ctx: AppContext) -> None:
            await message.reply(await hide_text(ctx, command.args or ""))

        @router.message(Command("unhide"))
        async def _unhide(message: Message, command: CommandObject, ctx: AppContext) -> None:
            await message.reply(await unhide_text(ctx, command.args or ""))

        @router.callback_query(F.data.startswith("st:h:"))
        async def _hide_button(cb: CallbackQuery, ctx: AppContext) -> None:
            source = layer(ctx)
            key = (cb.data or "").rsplit(":", 1)[-1]
            subjects = await source.subjects() if source else []
            subject = next((s.lower() for s in subjects if subject_key(s) == key), None)
            words = list(await ctx.kv.get("study_hide") or [])
            if subject is not None and subject not in words:
                await ctx.kv.set("study_hide", [*words, subject])
            await cb.answer()
            if isinstance(cb.message, Message):
                await cb.message.edit_text(await hide_text(ctx, ""), reply_markup=await hide_buttons(ctx))

        return router

    async def on_startup(self, ctx: AppContext) -> None:
        if not ctx.is_main:
            ctx.morning_sections.append(morning_section)
            ctx.onboarding.append(onboarding)


feature = StudyFeature()

__all__ = ["StudyFeature", "feature"]
