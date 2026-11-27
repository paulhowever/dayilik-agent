
from __future__ import annotations

import logging
from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from planner.features.base import Feature
from planner.features.group import pairs, relay
from planner.features.group.layer import STUDY_LAYER, StudyLayer
from planner.features.study import deeds
from planner.services.access import named, who
from planner.services.agenda import local_day
from planner.services.access.wizard import WIZARD, Question, Reply
from planner.services.assistant import PLAN_DAYS
from planner.services.setting_save import save_setting
from planner.services.subjects import STUDY_ROLE, Source
from planner.services.subjects import key as subject_key  # «скрыть <предмет>» (st:h:<key>)
from planner.settings import SettingSpec, parse_flag
from planner.storage import log_tag
from planner.text.agenda_lines import lesson_line, lesson_span, time_note
from planner.text.dates import fmt_day

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import Item

log = logging.getLogger(__name__)

NO_LAYER = "Расписания группы сейчас нет: попробуй через пару минут."  # a reply, a paragraph, after «Подключил.»
JOINED = "study_group"
ASKED = "state:study_asked"
ASK = ("…"
       "…")
WIZARD_ASK = "…"
WIZARD_GROUP = "…"
OTHER_GROUP = "…"
OFF = "…"
NOT_JOINED = "…"
OWNER_OFF = "…"
OUTSIDER = "…"
GONE = "…"
STUDY_LINE = "…"
DD_LINE = "/dd — твои дедлайны, дела без даты и заметки"  # his /help: /dd is his own list first (deeds)
# his chat model, once he joined (assistant_section)
TOLD = "Учёба его группы (пары и дедлайны группы, не его дела: не записывай, не переноси и не удаляй их):"


def _words(value: Any) -> list[str]:
    raw = value if isinstance(value, list) else str(value or "").replace(",", " ").split()
    return [str(v).strip().lower() for v in raw if str(v).strip()]


def _squeeze(text: str) -> str:
    return " ".join(text.lower().split())


# The group's layer is the process host's (his my.itmo, his group feature): he publishes it, guests read it.
async def _not_main(_event: object, ctx: AppContext) -> bool:
    return not ctx.runs_instance


async def _main(_event: object, ctx: AppContext) -> bool:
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
    lines += [relay.line(ctx, i) for i in await work(ctx)
              if i.start_at is not None and day <= local_day(ctx, i.start_at) <= day + timedelta(days=1)]
    if not lines:
        return None
    return "🎓 <b>Учёба</b>\n" + "\n".join(lines)


async def day_section(ctx: AppContext, day: date) -> list[str]:
    """His /day and /week (services/days): the classes of that day and the group's work due on it."""
    lines = [lesson_line(ctx.clock, i) for i in await lessons(ctx, day)]
    return lines + [relay.line(ctx, i) for i in await work(ctx)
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
    new = [w for w in _words(args) if w not in words]
    if new:
        words += new
        await ctx.kv.set("study_hide", words)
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


def ask_buttons() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="…", callback_data="st:g:y"),
        InlineKeyboardButton(text="Нет", callback_data="st:g:n")]])


async def ask(ctx: AppContext) -> None:
    await ctx.tg.send(await named_text(ctx, ASK), chat_id=ctx.owner.dm_chat, kb=ask_buttons())
    await ctx.kv.set(ASKED, True)


async def onboarding(ctx: AppContext) -> Question:
    if not offered(ctx):
        return Question("study", 1, WIZARD_ASK, (("…", "other"), ("Нет", "no")), wizard_answer)
    return Question("study", 1, WIZARD_ASK + WIZARD_GROUP, (
        ("…", "group"), ("…", "other"), ("Нет", "no")), wizard_answer,
        then=wizard_subjects)


async def wizard_answer(ctx: AppContext, choice: str) -> Reply:
    if choice == "no":
        return Reply("…")
    if choice != "group":
        return Reply("…" if offered(ctx) else "…", note=OTHER_GROUP)
    await save_setting(ctx, JOINED, True)
    return Reply("…", "пары группы", after=tell_owner, key=JOINED, value=True)


async def wizard_subjects(ctx: AppContext) -> tuple[str, InlineKeyboardMarkup | None] | None:
    return await joined_view(ctx) if await ctx.kv.get(JOINED) is True else None


async def resume(ctx: AppContext) -> None:
    if not offered(ctx) or await ctx.kv.has(JOINED) or await ctx.kv.get(ASKED) or await ctx.kv.get(WIZARD):
        return
    uid = ctx.owner.id
    if ctx.access is not None and uid is not None and await ctx.access.in_group(uid):
        await ctx.kv.set(JOINED, True)
        return
    await ask(ctx)


async def answer_group(ctx: AppContext, yes: bool) -> tuple[str, InlineKeyboardMarkup | None]:
    await save_setting(ctx, JOINED, yes)
    return await joined_view(ctx) if yes else (OFF, None)


async def joined_view(ctx: AppContext) -> tuple[str, InlineKeyboardMarkup | None]:
    if layer(ctx) is None:
        return f"…{NO_LAYER}", None
    return await hide_text(ctx, ""), await hide_buttons(ctx)


async def tell_owner(ctx: AppContext) -> None:
    uid, access = ctx.owner.id, ctx.access
    if access is None or uid is None or await access.in_group(uid) is not False:
        return
    user = access.users.get(uid)
    text = OUTSIDER.format(who=who(user) if user is not None else f"<code>{uid}</code>")
    await access.to_owner(text, InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="…", callback_data=f"st:off:{uid}")]]))


async def owner_off(ctx: AppContext, uid: int | None) -> str:
    guest = ctx.tenants.get(uid) if ctx.tenants is not None else None
    if guest is None:  # revoked, forgotten, wiped: his base is closed
        return GONE

    async def off() -> None:
        await guest.kv.set(JOINED, False)
        try:
            await guest.tg.send(await named_text(guest, OWNER_OFF), chat_id=guest.owner.dm_chat)
        except Exception:  # noqa: BLE001 - e.g. he blocked the bot: the layer is off all the same
            log.warning("could not tell %s the study layer is off", log_tag(uid))

    await guest.inflight.run(off())  # in his registry too: removing him waits for it before his base closes
    return "отключил"


async def unhide_text(ctx: AppContext, args: str) -> str:
    gone = {_squeeze(w) for w in _words(args)} | {_squeeze(args)}  # a word, or a whole subject a button hid
    await ctx.kv.set("study_hide", [w for w in await ctx.kv.get("study_hide") or [] if _squeeze(w) not in gone])
    return await hide_text(ctx, "")


class StudyFeature(Feature):
    name = "study"

    def settings(self) -> list[SettingSpec]:
        return [SettingSpec("study_hide", [], _words, doc="пары с этими словами не показывать (свои предметы)",
                            kind="rows", screen="study", row="text"),
                SettingSpec(JOINED, False, parse_flag, doc="…",
                            editable=False)]

    def help(self) -> list[str]:  # the owner's /help, as it was
        return ["/pairs [завтра|неделя] — пары группы; /day — сегодня и завтра; /dd — дедлайны по учёбе",
                "/hide <слово> и /unhide <слово> — скрыть или вернуть пары со словом (английский, физра)"]

    async def guest_help(self, ctx: AppContext) -> list[str]:
        if await joined(ctx):  # his /day is the core's, with the group's lines in it
            return ["/pairs [завтра|неделя] — пары группы",
                    f"{DD_LINE}, потом дедлайны группы; /dd стата — по предмету", self.help()[1],
                    "…"]
        return [DD_LINE, *([await named_text(ctx, STUDY_LINE)] if offered(ctx) else [])]

    def router(self) -> Router:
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
            await message.reply(await pairs.pairs_text(ctx, command.args or ""))

        @owner.message(Command("dd", "дд"))
        async def _his_dd(message: Message, command: CommandObject, ctx: AppContext) -> None:
            asked = (command.args or "").strip()
            await message.reply(await pairs.dd_text(ctx, asked) if asked else deeds.fit(await deeds.deeds_text(ctx)))

        @owner.callback_query(F.data.startswith("st:off:"))
        async def _off(cb: CallbackQuery, ctx: AppContext) -> None:
            raw = (cb.data or "").rsplit(":", 1)[-1]
            answer = await owner_off(ctx, int(raw) if raw.isdigit() else None)
            await cb.answer(answer)
            if answer != GONE and isinstance(cb.message, Message):
                await cb.message.edit_text(f"{cb.message.html_text}…", reply_markup=None)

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
            group = ""
            if await joined(ctx):
                group = NO_LAYER if layer(ctx) is None else await pairs.dd_text(
                    ctx, asked, work=lambda: work(ctx), lessons=lambda d: lessons(ctx, d))
                if asked:
                    await message.reply(group)
                    return
            own = await deeds.deeds_text(ctx)
            await message.reply(deeds.fit(f"{own}\n\n{group}" if group else own))

        @router.message(Command("study"))
        async def _study(message: Message, ctx: AppContext) -> None:
            if not offered(ctx) and not await joined(ctx):
                await message.reply("Учёбы группы в этом боте сейчас нет.")
                return
            now = "…" if await joined(ctx) else "…"
            await message.reply(f"{await named_text(ctx, ASK)}\n<i>{now}</i>", reply_markup=ask_buttons())

        @router.callback_query(F.data.in_({"st:g:y", "st:g:n"}))
        async def _group_button(cb: CallbackQuery, ctx: AppContext) -> None:
            yes, was = cb.data == "st:g:y", await joined(ctx)
            text, kb = await answer_group(ctx, yes)
            await cb.answer()
            if isinstance(cb.message, Message):
                await cb.message.edit_text(text, reply_markup=kb)
            if yes and not was:
                await tell_owner(ctx)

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
                await ctx.kv.set("study_hide", [*words, subject])
            await cb.answer()
            if isinstance(cb.message, Message):
                await cb.message.edit_text(await hide_text(ctx, ""), reply_markup=await hide_buttons(ctx))

        return root

    async def on_startup(self, ctx: AppContext) -> None:
        if not ctx.runs_instance:  # the host's own pairs come from his my.itmo, once
            ctx.morning_sections.append(morning_section)
            ctx.day_sections.append(day_section)
            ctx.assistant_sections.append(assistant_section)
            ctx.onboarding.append(onboarding)
            ctx.resume.append(resume)
            ctx.capture_roles.append(capture_roles)
            ctx.subject_sources.append(subject_source)


feature = StudyFeature()

__all__ = ["StudyFeature", "feature"]
