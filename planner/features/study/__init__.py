"""Another person's study layer: his classes and the group's study work, in his private chat.

What he sees is what the groupmates' chat shows (snapshot.py, the StudyLayer the owner's group feature fills), minus the
subjects he hides himself (study_hide: English and PE differ per person). No model: built by code, like the chat's.
The layer is the owner's GROUP's: a guest gets it only once the owner adds him (study_group in the guest's base, set by
the owner's button on his /users row, st:on; guests are never asked and never join themselves); until then
nothing of it is shown. The owner's st:off or the guest's own /study takes it away. In the owner's context
it answers his /pairs and /dd from his own plan,
which already has the classes (links.itmo, group). A guest's /dd is his own list first, joined or not (deeds.py).
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING

from contextlib import suppress

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from planner.features.base import Feature
from planner.features.study import deeds, pairs
from planner.features.study.lines import line as work_line
from planner.features.study.snapshot import STUDY_LAYER, StudyLayer
from planner.services.access import named
from planner.services.agenda import local_day
from planner.services import hints, layer_ask
from planner.services import subjects as his_subjects
from planner.services.assistant import PLAN_DAYS
from planner.services.setting_save import save_setting
from planner.services.subjects import STUDY_ROLE, Source
from planner.services.subjects import key as subject_key  # «скрыть <предмет>» (st:h:<key>)
from planner.settings import SettingSpec, parse_flag
from planner.storage import log_tag
from planner.text.agenda_lines import lesson_line, lesson_span, time_note
from planner.text.dates import fmt_day
from planner.text.study_query import Query, parse_study_query

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import Item

log = logging.getLogger(__name__)

NO_LAYER = "Расписания группы сейчас нет: попробуй через пару минут."  # a reply, a paragraph, after «Подключил.»
JOINED = "study_group"
# The texts assume no one's gender: no «её/его» about people, {owner} only with a present tense.
NOT_JOINED = "Пары и дедлайны группы тут включает {owner} — попроси, если вы учитесь вместе."
ON_NOW = "Пары и дедлайны группы у тебя включены: /pairs, /dd."  # his /study once he is in
OFF = "Пары и дедлайны группы выключил. Твои дела на месте."  # his own «Выключить»
OWNER_ON = "Теперь тут пары и дедлайны вашей группы: /pairs, /dd. Скрыть предмет — /hide."  # the owner's st:on
OWNER_OFF = "Пары и дедлайны группы выключены. Твои дела на месте."  # the owner's st:off
ASK_SENT = "Запрос отправлен. {owner} ответит — если включит, пары группы придут сюда."  # his «Попросить»
ASK_NOT_NOW = "На запрос пар группы ответ — «не сейчас». Попросить снова — /study."
GONE = "этого человека уже нет"  # the owner's toast: revoked, forgotten, wiped
STUDY_LINE = "/study — пары и дедлайны группы: их включает {owner}"  # his /help before the owner adds him
DD_LINE = "/dd — твои дедлайны, дела без даты и заметки"  # his /help: /dd is his own list first (deeds)
# his chat model, once he joined (assistant_section)
TOLD = "Учёба его группы (пары и дедлайны группы, не его дела: не записывай, не переноси и не удаляй их):"


def _squeeze(text: str) -> str:
    return " ".join(text.lower().split())


# The group's layer is the process host's (his my.itmo, his group feature): he publishes it, guests read it.
async def _not_main(_event: object, ctx: AppContext) -> bool:
    return not ctx.runs_instance


async def _main(_event: object, ctx: AppContext) -> bool:  # the owner's context
    return ctx.runs_instance


async def _owner_press(cb: CallbackQuery, ctx: AppContext) -> bool:
    """A button the owner himself pressed in his own context (his private chat or «бот»), never a guest's."""
    return ctx.runs_instance and ctx.owner.is_owner(cb.from_user.id)


def layer(ctx: AppContext) -> StudyLayer | None:
    found = ctx.extras.get(STUDY_LAYER)
    if not isinstance(found, StudyLayer) or ctx.runs_instance or not found.ready(ctx.clock.today()):
        return None
    return found


def offered(ctx: AppContext) -> bool:
    """The owner's instance has the group's layer (its group feature), ready today or not: the question and /study
    are his then; the first minute after midnight or a failed refresh is no reason to skip them."""
    return isinstance(ctx.extras.get(STUDY_LAYER), StudyLayer) and not ctx.runs_instance


async def joined(ctx: AppContext) -> bool:
    return bool(await ctx.kv.get(JOINED))


async def capture_roles(ctx: AppContext) -> list[str]:
    """His news may go to itmo once he joined the group's layer (ctx.plan_roles): the study topic is the group's."""
    return [STUDY_ROLE] if await joined(ctx) else []


async def subject_source(ctx: AppContext) -> Source | None:
    """His subjects once he joined: the group's — the layer's classes, minus those he
    hides, with the group's abbreviations, words and teachers of them; None before he joined or without a layer."""
    source = await his_layer(ctx)
    if source is None:
        return None
    hide = [str(w) for w in await ctx.kv.get("study_hide") or []]
    names = [n for n in source.names() if not any(w in n.lower() for w in hide)]
    kept, words = set(names), source.words()
    teachers = {t: [n for n in taught if n in kept] for t, taught in source.teachers().items()}
    return Source(names=names, slang={k: n for k, n in source.slang().items() if n in kept},
                  words={n: words.get(n, []) for n in names}, teachers={t: ns for t, ns in teachers.items() if ns},
                  days={d: [n for n in found if n in kept] for d, found in source.classes().items()},
                  still=source.still())


async def his_layer(ctx: AppContext) -> StudyLayer | None:
    """The layer, once he said he is from the group; else None, as without a layer."""
    return layer(ctx) if await joined(ctx) else None


async def named_text(ctx: AppContext, text: str) -> str:
    """A text with the owner's name ({owner}): his own setting, through the access facade."""
    return await ctx.access.named_text(text) if ctx.access is not None else named(text, "")


async def closed(ctx: AppContext) -> str | None:
    """The line his study command gets instead of an answer: not his (he did not join), or no layer now; None when
    the group's layer is his to read."""
    if not await joined(ctx):
        return await named_text(ctx, NOT_JOINED)
    return NO_LAYER if layer(ctx) is None else None


async def hidden(ctx: AppContext, item: Item) -> bool:
    words = await ctx.kv.get("study_hide") or []
    seen = " ".join(f"{item.title} {item.subject or ''}".split()).lower()  # as subjects() names it
    return any(w in seen for w in words)



async def lessons(ctx: AppContext, day: date) -> list[Item]:
    source = await his_layer(ctx)
    return [i for i in await source.lessons(day) if not await hidden(ctx, i)] if source else []


async def work(ctx: AppContext) -> list[Item]:
    source = await his_layer(ctx)
    return [i for i in await source.work() if not await hidden(ctx, i)] if source else []


async def morning_section(ctx: AppContext, day: date, shown: frozenset[int]) -> str | None:
    """His classes of the day and the group's study work due today or tomorrow; None on a day with neither."""
    lines = [lesson_line(ctx.clock, i) for i in await lessons(ctx, day)]
    lines += [work_line(ctx, i) for i in await work(ctx)
              if i.start_at is not None and day <= local_day(ctx, i.start_at) <= day + timedelta(days=1)]
    if not lines:
        return None
    return "🎓 <b>Учёба</b>\n" + "\n".join(lines)


async def day_section(ctx: AppContext, day: date) -> list[str]:
    """His /day and /week (services/days): the classes of that day and the group's work due on it."""
    lines = [lesson_line(ctx.clock, i) for i in await lessons(ctx, day)]
    return lines + [work_line(ctx, i) for i in await work(ctx)
                    if i.start_at is not None and local_day(ctx, i.start_at) == day]


def _ago(n: int) -> str:
    return {0: "сегодня", 1: "завтра", -1: "вчера"}.get(n, f"через {n} дн." if n > 0 else f"{-n} дн. назад")


async def assistant_section(ctx: AppContext, _talk: str) -> str | None:
    """What his chat model is told of the group's study once he joined: a line a day, over the days his plan in
    the prompt covers (the week back for the work, as its deadlines), the classes with their time, then the work due
    that day; his hidden subjects are left out. None when he did not join, or on days with nothing."""
    if await his_layer(ctx) is None:
        return None
    today = ctx.clock.today()
    due: dict[date, list[str]] = {}
    for i in await work(ctx):
        if i.start_at is not None:
            note = time_note(ctx.clock, i)
            due.setdefault(local_day(ctx, i.start_at), []).append(" ".join(f"{i.title} {note}".split()))
    lines = []
    for n in range(-7, PLAN_DAYS):
        day = today + timedelta(days=n)
        parts = []
        if n >= 0 and (classes := await lessons(ctx, day)):  # the snapshot's classes start today
            parts.append("пары " + ", ".join(f"{lesson_span(ctx.clock, i)} {' '.join(i.title.split())}"
                                              for i in classes))
        if day in due:
            parts.append("сдать: " + ", ".join(due[day]))
        if parts:
            lines.append(f"- {fmt_day(day)} ({_ago(n)}): " + "; ".join(parts))
    return "\n".join([TOLD, *lines]) if lines else None


async def hide_text(ctx: AppContext, args: str) -> str:
    words = list(await ctx.kv.get("study_hide") or [])
    new = [w for w in pairs.words(args) if w not in words]
    if new:
        words += new
        await save_setting(ctx, "study_hide", words)  # journaled: /undo takes the hide back
    source = await his_layer(ctx)
    subjects = await source.subjects() if source else []
    shown = ", ".join(escape(s) for s in subjects if not any(w in s.lower() for w in words)) or "—"
    hidden_now = ", ".join(escape(w) for w in words) or "ничего"
    return (f"Скрыто: {hidden_now}\nВидно: {shown}\n\n<i>/hide англ — скрыть пары со словом, "
            "/unhide англ — вернуть</i>")


async def hide_buttons(ctx: AppContext) -> InlineKeyboardMarkup | None:
    """«скрыть <предмет>» for each subject still shown (st:h:<subject_key>)."""
    source = await his_layer(ctx)
    subjects = await source.subjects() if source else []
    words = list(await ctx.kv.get("study_hide") or [])
    rows = [[InlineKeyboardButton(text=f"скрыть {s[:40]}", callback_data=f"st:h:{subject_key(s)}")]
            for s in subjects if not any(w in s.lower() for w in words)]
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def off_button() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Выключить", callback_data="st:g:n")]])


async def person_button(ctx: AppContext) -> tuple[str, str] | None:
    """His row on the owner's /users (ctx.person_buttons, run in his context): add him to the group's layer, or take
    him off it; None without the layer on the instance and him not in it."""
    uid = ctx.owner.id
    if uid is None:
        return None
    if await joined(ctx):
        return "🎓 убрать пары группы", f"st:off:{uid}"
    return ("🎓 дать пары группы", f"st:on:{uid}") if offered(ctx) else None


async def owner_turn(ctx: AppContext, uid: int | None, on: bool) -> str:
    """The owner's st:on or st:off (his context): that guest's study_group in his own base, one line to him when it
    changed; the toast for the owner."""
    guest = ctx.tenants.get(uid) if ctx.tenants is not None else None
    if guest is None:  # revoked, forgotten, wiped: his base is closed
        return GONE

    async def turn() -> None:
        if bool(await guest.kv.get(JOINED)) == on:  # a second tap: no second line
            return
        await guest.kv.set(JOINED, on)
        try:
            await guest.tg.send(OWNER_ON if on else OWNER_OFF, chat_id=guest.owner.dm_chat)
        except Exception:  # noqa: BLE001 - e.g. he blocked the bot: the layer is turned all the same
            log.warning("could not tell %s the study layer is %s", log_tag(uid), "on" if on else "off")

    await guest.inflight.run(turn())  # in his registry too: removing him waits for it before his base closes
    return "добавил" if on else "отключил"


async def _give(ctx: AppContext, uid: int) -> str:
    return await owner_turn(ctx, uid, True)


ASKED = layer_ask.Layer("study", "пары группы", "🎓 дать пары группы", ASK_SENT, ASK_NOT_NOW, has=joined, turn=_give)


async def unhide_text(ctx: AppContext, args: str) -> str:
    gone = {_squeeze(w) for w in pairs.words(args)} | {_squeeze(args)}  # a word, or a whole subject a button hid
    await save_setting(ctx, "study_hide",
                       [w for w in await ctx.kv.get("study_hide") or [] if _squeeze(w) not in gone])
    return await hide_text(ctx, "")


class StudyFeature(Feature):
    name = "study"

    def settings(self) -> list[SettingSpec]:
        return [SettingSpec("study_hide", [], pairs.words, doc="пары с этими словами не показывать (свои предметы)",
                            kind="rows", screen="study", row="text"),
                SettingSpec(JOINED, False, parse_flag, doc="пары и дедлайны группы владельца (включает владелец)",
                            editable=False)]  # the owner's /users turns it on; /settings never lists it

    def help(self) -> list[str]:  # the owner's /help, as it was
        return ["/pairs [завтра|неделя] — пары группы; /day — сегодня и завтра; /dd — дедлайны по учёбе",
                "/hide <слово> и /unhide <слово> — скрыть или вернуть пары со словом (английский, физра)"]

    async def guest_help(self, ctx: AppContext) -> list[str]:
        if await joined(ctx):  # his /day is the core's, with the group's lines in it
            return ["/pairs [завтра|неделя] — пары группы",
                    f"{DD_LINE}, потом дедлайны группы; /dd стата — по предмету", self.help()[1],
                    "/study — выключить пары и дедлайны группы"]
        return [DD_LINE, *([await named_text(ctx, STUDY_LINE)] if offered(ctx) else [])]

    def router(self) -> Router:
        """The guest's commands and buttons (`_not_main`), and the owner's st:on and st:off on his /users rows (his
        own context only)."""
        root = Router(name="study")
        router = Router(name="study.guest")
        router.message.filter(F.chat.type == "private", _not_main)
        router.callback_query.filter(_not_main)
        owner = Router(name="study.owner")
        owner.callback_query.filter(_owner_press)
        owner.message.filter(_main)
        root.include_router(router)
        root.include_router(owner)

        @owner.message(Command("pairs", "пары"))
        async def _his_pairs(message: Message, command: CommandObject, ctx: AppContext) -> None:
            """The owner's /pairs: the classes of his own plan, as the groupmates' chat draws them."""
            await message.reply(await pairs.pairs_text(ctx, command.args or ""))

        @owner.message(Command("dd", "дд"))
        async def _his_dd(message: Message, command: CommandObject, ctx: AppContext) -> None:
            """The owner's /dd: his deadlines, deeds without a date and notes, itmo among them (once);
            «/dd стата», «/dd до пт» — his study work of that subject or those days."""
            asked = (command.args or "").strip()
            if asked and not deeds.asks_important(asked):
                await message.reply(await pairs.dd_text(ctx, asked))
                return
            await message.reply(deeds.fit(await deeds.deeds_text(ctx, important=bool(asked))))

        @owner.callback_query(F.data.startswith(("st:on:", "st:off:")))
        async def _turn(cb: CallbackQuery, ctx: AppContext) -> None:
            _, action, raw = (cb.data or "").split(":", 2)
            answer = await owner_turn(ctx, int(raw) if raw.isdigit() else None, action == "on")
            await cb.answer(answer)
            if answer == GONE or not isinstance(cb.message, Message) or ctx.access is None:
                return
            text, markup = await ctx.access.users_view()  # the list again, the row's button turned
            with suppress(TelegramBadRequest):  # «message is not modified»: a second tap
                await cb.message.edit_text(text, reply_markup=markup)

        async def _closed(message: Message, ctx: AppContext) -> bool:
            """Not his (he did not join) or no layer now: one line instead."""
            line = await closed(ctx)
            if line is not None:
                await message.reply(line)
            return line is not None

        @router.message(Command("pairs", "пары"))
        async def _pairs(message: Message, command: CommandObject, ctx: AppContext) -> None:
            if await _closed(message, ctx):
                return
            await message.reply(await pairs.pairs_text(ctx, command.args or "", lessons=lambda d: lessons(ctx, d)))

        @router.message(Command("dd", "дд"))
        async def _dd(message: Message, command: CommandObject, ctx: AppContext) -> None:
            """His own deadlines, deeds and notes without a date (deeds), then the group's work once he joined;
            «/dd стата», «/dd до пт» read the group's work only (a subject or days of it)."""
            asked = (command.args or "").strip()
            if deeds.asks_important(asked):  # his own high deeds: the group's work has no level
                await message.reply(deeds.fit(await deeds.deeds_text(ctx, important=True)))
                return
            if asked and await joined(ctx):  # the group's work of a subject or of days
                await message.reply(NO_LAYER if layer(ctx) is None else await pairs.dd_text(
                    ctx, asked, work=lambda: work(ctx), lessons=lambda d: lessons(ctx, d)))
                return
            await message.reply(await dd_all(ctx))

        @router.message(Command("study"))
        async def _study(message: Message, ctx: AppContext) -> None:
            """Once he is in: «Выключить». Before: who turns it on — never a «Да» of his own."""
            if await joined(ctx):
                await message.reply(ON_NOW, reply_markup=off_button())
            elif offered(ctx):  # he may ask; the owner decides on his card
                await message.reply(await named_text(ctx, NOT_JOINED), reply_markup=layer_ask.ask_button("study"))
            else:
                await message.reply("Учёбы группы в этом боте сейчас нет.")

        @router.callback_query(F.data.in_({"st:g:y", "st:g:n"}))
        async def _group_button(cb: CallbackQuery, ctx: AppContext) -> None:
            """His «Выключить»; a «Да» (st:g:y) left in his chat from before joins nothing."""
            if cb.data == "st:g:y":
                await cb.answer(await named_text(ctx, NOT_JOINED) if not await joined(ctx) else None)
                return
            await save_setting(ctx, JOINED, False)
            await cb.answer()
            if isinstance(cb.message, Message):
                await cb.message.edit_text(OFF, reply_markup=None)

        @router.message(Command("hide"))
        async def _hide(message: Message, command: CommandObject, ctx: AppContext) -> None:
            if not await _closed(message, ctx):
                await message.reply(await hide_text(ctx, command.args or ""))

        @router.message(Command("unhide"))
        async def _unhide(message: Message, command: CommandObject, ctx: AppContext) -> None:
            if not await _closed(message, ctx):
                await message.reply(await unhide_text(ctx, command.args or ""))

        @router.callback_query(F.data.startswith("st:h:"))
        async def _hide_button(cb: CallbackQuery, ctx: AppContext) -> None:
            line = await closed(ctx)  # a «скрыть» left from before his «Нет» or the owner's «Отключить»
            if line is not None:
                await cb.answer(line)
                return
            source = await his_layer(ctx)
            key = (cb.data or "").rsplit(":", 1)[-1]
            subjects = await source.subjects() if source else []
            subject = next((s.lower() for s in subjects if subject_key(s) == key), None)
            words = list(await ctx.kv.get("study_hide") or [])
            if subject is not None and subject not in words:
                await save_setting(ctx, "study_hide", [*words, subject])
            await cb.answer()
            if isinstance(cb.message, Message):
                await cb.message.edit_text(await hide_text(ctx, ""), reply_markup=await hide_buttons(ctx))

        root.callback_query.register(_command_button, F.data.in_({f"{hints.COMMAND}pairs", f"{hints.COMMAND}dd"}))
        return root

    async def on_startup(self, ctx: AppContext) -> None:
        ctx.discover.append(hints.command_offer(PAIRS_KEY, hints.PAIRS_WEEK, "pairs", asks_pairs))
        ctx.discover.append(hints.command_offer(DD_KEY, hints.ALL_DEADLINES, "dd", asks_deadlines))
        if ctx.runs_instance or offered(ctx):  # the guest asks where the group's layer is; the owner gives
            ctx.layer_asks[ASKED.key] = ASKED
        if not ctx.runs_instance:  # the host's own pairs come from his my.itmo, once
            ctx.morning_sections.append(morning_section)
            ctx.day_sections.append(day_section)
            ctx.assistant_sections.append(assistant_section)
            ctx.person_buttons.append(person_button)
            ctx.capture_roles.append(capture_roles)
            ctx.subject_sources.append(subject_source)


async def dd_all(ctx: AppContext) -> str:
    """A bare /dd: the owner's deadlines, deeds and notes; a guest's own first, then the group's work once he joined."""
    if ctx.runs_instance:
        return deeds.fit(await deeds.deeds_text(ctx))
    group = ""
    if await joined(ctx):
        group = NO_LAYER if layer(ctx) is None else await pairs.dd_text(
            ctx, "", work=lambda: work(ctx), lessons=lambda d: lessons(ctx, d))
    own = await deeds.deeds_text(ctx)
    return deeds.fit(f"{own}\n\n{group}" if group else own)


# The next-step buttons under the model's answer: chosen by code
PAIRS_KEY, DD_KEY = "state:offer:pairs", "state:offer:dd"


async def _read(ctx: AppContext, event: hints.Occasion) -> Query:
    return parse_study_query(event.text, ctx.clock.today(), await his_subjects.names(ctx),
                             await his_subjects.glossary(ctx))


async def asks_pairs(ctx: AppContext, event: hints.Occasion) -> bool:
    """A question about classes («что завтра по парам», «когда стата»), his classes to show (a guest: the layer)."""
    if not ctx.runs_instance and await his_layer(ctx) is None:
        return False
    query = await _read(ctx, event)
    return query.kind == "pairs" or (query.kind is None and query.subject is not None)


async def asks_deadlines(ctx: AppContext, event: hints.Occasion) -> bool:
    """A question about deadlines («какие дедлайны», «что сдавать»)."""
    return (await _read(ctx, event)).kind == "work"


async def _command_button(cb: CallbackQuery, ctx: AppContext) -> None:
    """«📅 Пары недели» / «📌 Все сроки» pressed: the command's output as a reply, from this person's own base only;
    a press by someone else, with hints off or the layer gone is «Устарело»."""
    message = cb.message if isinstance(cb.message, Message) else None
    is_pairs = cb.data == f"{hints.COMMAND}pairs"
    if (message is None or not ctx.owner.is_owner(cb.from_user.id) or not await ctx.kv.get("hints")
            or (is_pairs and not ctx.runs_instance and await closed(ctx) is not None)):
        await cb.answer("Устарело")
        return
    await hints.pressed(ctx, PAIRS_KEY if is_pairs else DD_KEY)
    await cb.answer()
    if is_pairs:
        text = await pairs.pairs_text(ctx, "неделя", lessons=None if ctx.runs_instance else lambda d: lessons(ctx, d))
    else:
        text = await dd_all(ctx)
    await message.reply(text)


feature = StudyFeature()

__all__ = ["StudyFeature", "feature"]
