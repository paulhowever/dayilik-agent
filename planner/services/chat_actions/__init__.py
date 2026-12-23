"""Requests in the «бот» chat that change something: hide classes from my.itmo, remember a fact, change a setting,
close a plan item he says is done («сдал лабу по стате»: the code finds the item, the model only names it), skip or
move one occurrence of a routine («в пт тренировки не будет», «тренировка в чт вместо пт»), move an
item to another plan topic or take its date off («перенеси реферат в itmo, без дедлайна»), give a class
its own link («запомни: на лекцию по матану всегда эта ссылка»: a «remember» with a link and a class
the code finds becomes the class_links rule, which the my.itmo sync puts on every lesson of that class).

The chat model answers as usual and, when the message asks for one of these, also names the action — the same
single call, no extra tokens. The bot never acts on the model's word alone: the answer carries «Да / Нет» and
only «Да» applies it. A setting goes through the same validation as /settings and only from a short list of
owner-facing keys (quiet topics, the bot topic and the like can't be touched from the chat at all).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from datetime import date
from html import escape
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.services.chat_actions import classes, done, drop, level, memory, rename, skip, subjects_fix
from planner.services.chat_actions import move as moving
from planner.services.chat_actions import share as sharing
from planner.services.chat_actions.base import WEEKDAY_SYNONYMS, WORD_SYNONYMS, Prepared, Proposed
from planner.services.chat_actions.done import _WORD_RE, DONE_SCORE, _words, done_question, items_matched
from planner.services.chat_actions.memory import (
    MAX_FACTS,
    URL_RE,
    facts_text,
    lessons_matched,
    link_rule,
    memory_command,
)
from planner.services.chat_actions.move import (
    MOVE_WORDS,
    UNDATED_RE,
    _move_arg,
    _role,
    date_answer,
    end_ask,
    move,
    move_asked,
    move_button,
    move_question,
    moved_news,
    moves,
    no_topic,
    where,
)
from planner.services.chat_actions.skip import ARROW_RE, _day_word, routines_matched, skip_question
from planner.services import rights
from planner.services.rights import PERSON_CHAT as PERSON_SETTINGS
from planner.services.rights import SETTINGS_ALLOWED
from planner.services.setting_save import one_group, save_setting
from planner.settings import validate_setting
from planner.text import guest_settings
from planner.text.dates import WEEKDAY_KEYS, WEEKDAY_SHORT
from planner.text.study import link_label
from planner.topics import PLAN_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

__all__ = [
    "ARROW_RE", "DONE_SCORE", "KINDS", "MAX_FACTS", "MOVE_WORDS", "NOT_OFFERED", "SETTINGS_ALLOWED", "UNDATED_RE",
    "URL_RE", "WEEKDAY_SYNONYMS", "WORD_SYNONYMS", "Prepared", "Proposed", "date_answer", "describe", "done_question",
    "end_ask", "facts_text", "items_matched", "lessons_matched", "link_rule", "memory_command", "move", "move_asked",
    "bundle", "move_button", "move_question", "moved_news", "moves", "no_topic", "normalize", "offered", "prepare",
    "prompt_part", "propose", "remember_asked", "resolve", "routines_matched", "skip_question", "where",
]

KINDS = ("hide_lessons", "remember", "setting", "done", "move", "drop", "rename", "skip", "share")
NOT_OFFERED = "Так здесь не умею."  # an action of the owner's the model named for another person anyway


def prompt_part(roles: tuple[str, ...] = PLAN_ROLES, *, own: bool = True) -> str:
    """The actions the chat model may name. own: the owner's chat, his text as it was; another person's (own False)
    has no my.itmo to hide classes of, only his own settings, and only his roles (ctx.plan_roles) to move an item to."""
    if not own:
        return _person_part(roles)
    keys = "; ".join(f"{k} — {v}" for k, v in SETTINGS_ALLOWED.items())
    return f"""Действия (поля action и action_arg; в остальных случаях action = "none", action_arg = ""):
- hide_lessons — он просит не показывать какие-то пары из расписания my.itmo («лаб по питону в четверг у меня \
нет»); action_arg — слова ровно из названия пары в плане ниже (латиницей, если там латиница) и тип в скобках, \
плюс день недели двумя буквами пн…вс, если он назван: «чт python лаба»;
- remember — он просит запомнить факт о себе или своих правилах («запомни: зал теперь вт и чт»), в том числе \
ссылку на пару; action_arg — этот факт одной короткой фразой, с названием пары, если она названа;
- setting — он просит поменять настройку бота; action_arg — «ключ значение», ключ только из списка: {keys};
- done — он сообщает, что сделал, сдал или закрыл дело из плана ниже («сдал лабу по стате», «купил воду»); \
action_arg — слова из названия этого пункта в плане («лаба стат»), несколько дел — через «;» («лаба стат; \
дз музей»); если такого дела в плане нет, не выбирай;
- move — он просит перенести дело из плана на другой день, в другую тему или убрать у него дату или дедлайн, \
или сообщает, что дело из плана перенесли («клк перенесли на 27.10», «поставь его на 27е», «перемести это в \
itmo», «это учёба», «без дедлайна»); action_arg — «на день: слова из названия пункта», «тема: слова», «без даты: \
слова» или «тема без даты: слова» («на 27.10: клк», «itmo без даты: теория museum»); день — дата 27.10 или пн…вс; \
перенесли, а на когда — не сказал: «на ?: слова»; тема — одна из: {", ".join(PLAN_ROLES)}; «это» — дело из \
предыдущих сообщений диалога; перенос дела из плана — это move, не запись в план;
- drop — он просит убрать или удалить дело из плана совсем («удали клк», «убери это из плана», «просто \
убери»); action_arg — слова из названия пункта; «убери дату» — это move «без даты», не drop;
- rename — он просит переименовать дело из плана или поменять его текст («поменяй таску про турнир с \
«Записаться» на «Участвовать»»); action_arg — «слова из названия пункта -> новое название целиком», а если просит \
и убрать дату — «без даты: слова -> новое название»;
- skip — он говорит, что одного занятия из повторяющихся (тренировка, пара, встреча по расписанию) в какой-то день \
не будет или оно переносится на другой день («в пт тренировки не будет», «тренировка в чт вместо пт»); \
action_arg — «слова из названия: день» или «слова из названия: день -> новый день», день — пн…вс, «завтра» или \
дата 23.10: «тренировка: пт», «тренировка: пт -> чт»;
- share — он просит отправить группе дело, которое уже есть в плане («отправь группе лабу по стате»); action_arg — \
слова из названия пункта.
Если заполняешь action, в text одной фразой скажи, что предлагаешь («Предлагаю скрыть…»): под ответом появятся \
кнопки «Да / Нет»; сам ты ничего не меняешь и никогда не пишешь «скрыл», «запомнил», «сделал», «перенёс»."""


def _person_part(roles: tuple[str, ...]) -> str:
    keys = "; ".join(f"{k} — {rights.CHAT_DOCS[k]}" for k in PERSON_SETTINGS)
    others = [r for r in roles if r != "summary"]
    if others:
        move = f"""- move — он просит перенести дело из плана на другой день, в другую тему или убрать у него дату \
или дедлайн, или сообщает, что дело из плана перенесли («отчёт перенесли на 27.10», «поставь его на пт», «перенеси \
это в {others[0]}», «без дедлайна»); action_arg — «на день: слова из названия пункта», «тема: слова», «без даты: \
слова» или «тема без даты: слова» («на 27.10: отчёт», «{others[0]} без даты: отчёт»); день — дата 27.10 или пн…вс; \
перенесли, а на когда — не сказал: «на ?: слова»; тема — одна из: {", ".join(roles)}; «это» — дело из предыдущих \
сообщений диалога; перенос дела из плана — это move, не запись в план;"""
    else:
        move = """- move — он просит перенести дело из плана на другой день или убрать у него дату или дедлайн, или \
сообщает, что дело из плана перенесли («отчёт перенесли на 27.10», «поставь его на пт», «без дедлайна», «это без \
даты»); action_arg — «на день: слова из названия пункта» или «без даты: слова» («на 27.10: отчёт»); день — дата \
27.10 или пн…вс; перенесли, а на когда — не сказал: «на ?: слова»; «это» — дело из предыдущих сообщений диалога; \
перенос дела из плана — это move, не запись в план;"""
    move += """
- drop — он просит убрать или удалить дело из плана совсем («удали отчёт», «убери это из плана», «просто \
убери»); action_arg — слова из названия пункта; «убери дату» — это move «без даты», не drop;"""
    return f"""Действия (поля action и action_arg; в остальных случаях action = "none", action_arg = ""):
- remember — он просит запомнить факт о себе или своих правилах («запомни: по пятницам я работаю из дома»); \
action_arg — этот факт одной короткой фразой;
- setting — он просит поменять настройку бота; action_arg — «ключ значение», ключ только из списка: {keys};
- done — он сообщает, что сделал, сдал или закрыл дело из плана ниже («сдал отчёт», «купил воду»); action_arg — \
слова из названия этого пункта в плане («отчёт»), несколько дел — через «;»; если такого дела в плане нет, не \
выбирай;
{move}
- rename — он просит переименовать дело из плана или поменять его текст («поменяй таску про турнир с \
«Записаться» на «Участвовать»»); action_arg — «слова из названия пункта -> новое название целиком», а если просит \
и убрать дату — «без даты: слова -> новое название»;
- skip — он говорит, что одного занятия из повторяющихся (тренировка, пара, встреча по расписанию) в какой-то день \
не будет или оно переносится на другой день («в пт тренировки не будет», «тренировка в чт вместо пт»); \
action_arg — «слова из названия: день» или «слова из названия: день -> новый день», день — пн…вс, «завтра» или \
дата 23.10: «тренировка: пт», «тренировка: пт -> чт».
Если заполняешь action, в text одной фразой скажи, что предлагаешь («Предлагаю перенести…»): под ответом появятся \
кнопки «Да / Нет»; сам ты ничего не меняешь и никогда не пишешь «запомнил», «сделал», «перенёс»."""


def _setting_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def normalize(kind: str, arg: str) -> Proposed | None:
    """The action as the bot will apply it, or None when the model's proposal is not acceptable."""
    arg = " ".join(str(arg or "").split())
    if kind == "hide_lessons":
        words = [WEEKDAY_SYNONYMS.get(w, WORD_SYNONYMS.get(w, w)) for w in arg.lower().replace(",", " ").split()]
        rule = " ".join(dict.fromkeys(words))
        if not rule or len(rule) > 80 or all(w in WEEKDAY_SHORT for w in rule.split()):
            return None
        return Proposed(kind, rule)
    if kind == "remember":
        return Proposed(kind, arg[:300]) if arg else None
    if kind == "done":  # the words of titles, «;» between deeds; prepare swaps them for the ids of the items
        return Proposed(kind, arg[:360]) if _words(arg) else None
    if kind in ("drop", "share"):  # the words of a title; reply() swaps them for the id of the item they match
        return Proposed(kind, arg[:120]) if _words(arg) else None
    if kind == "move":  # «тема на день без даты» before the colon, the words of a title after it; reply() finds it
        head, sep, words = arg.partition(":")
        topic = next((r for w in _WORD_RE.findall(head.lower()) if (r := _role(w))), None)
        undated = bool(UNDATED_RE.search(head.lower()))
        day = None if undated else moving._day_word(head)
        if not sep or not (topic or undated or day) or not _words(words):
            return None
        return Proposed(kind, f"{topic or '-'} {int(undated)} {day or moving.NO_DAY} {words.strip()[:120]}")
    if kind == "rename":  # «без даты: слова -> новое название»; prepare finds the item
        return rename.normalize(arg)
    if kind == "skip":  # «тренировка: пт -> чт»: the day, the new day or «-», the words; reply() finds the item
        words, sep, days = arg.rpartition(":")
        said = [_day_word(d) for d in ARROW_RE.split(days.strip(), maxsplit=1)]
        if not sep or not _words(words) or not all(said):
            return None
        return Proposed(kind, f"{said[0]} {said[1] if len(said) > 1 else '-'} {words.strip()[:120]}")
    if kind == "setting":
        key, _, raw = arg.partition(" ")
        if key not in rights.CHAT_DOCS or not raw:
            return None
        try:
            value = validate_setting(key, _setting_value(raw))
        except ValueError:
            return None
        return Proposed(kind, f"{key} {json.dumps(value, ensure_ascii=False)}")
    return None


_REMEMBER_RE = re.compile(r"^\s*(?:запомни|учти\s+на\s+будущее)\b[:,]?\s*(?:что\b\s*)?", re.I)


def remember_asked(message: str) -> Proposed | None:
    """«запомни что меня зовут Аня»: the model named no action, the code does — a message that starts with
    «запомни», «учти на будущее» is a request to keep a fact, never prose the claim filter would turn into a refusal."""
    fact = " ".join(_REMEMBER_RE.sub("", message, count=1).split()) if _REMEMBER_RE.match(message) else ""
    return normalize("remember", fact)


def bundle(parts: list[Proposed]) -> Proposed:
    """Several actions under one «Да» (study from a file): the code's own proposals, never the model's arg."""
    return Proposed("bundle", json.dumps([[q.kind, q.arg] for q in parts], ensure_ascii=False))


def bundle_parts(p: Proposed) -> list[Proposed]:
    return [Proposed(str(k), str(a)) for k, a in json.loads(p.arg) if k in APPLY and k != "bundle"]


def describe(p: Proposed) -> str:
    if p.kind in OWN:
        return OWN[p.kind][1](p)
    if p.kind == "bundle":
        return "\n".join(f"{n}) {describe(q)}" for n, q in enumerate(bundle_parts(p), 1))
    if p.kind == "add_classes":
        return classes.describe(p)
    if p.kind == "hide_lessons":
        return f"не показывать пары «{escape(p.arg)}»"
    if p.kind == "remember":
        return f"запомнить: «{escape(p.arg)}»"
    if p.kind == "abbrev":
        short, _, full = p.arg.partition("\t")
        return f"сокращение «{escape(short)}» = {escape(full)}"
    if p.kind == "subjects_fix":
        return "поправить предметы пунктов itmo"
    if p.kind == "class_link":
        url, _, key = p.arg.partition(" ")
        return f"ссылка для «{escape(key)}»: {link_label(url)} {escape(url)} вместо ссылки из my.itmo"
    if p.kind == "move":
        topic, undated, day, _ = _move_arg(p.arg)
        return f"перенести: {where(topic, undated, date.fromisoformat(day) if day != moving.NO_DAY else None)}"
    if p.kind == "drop":
        return "убрать из плана"
    if p.kind == "rename":
        return "переименовать пункт"
    if p.kind == "share":
        return "отправить группе"
    if p.kind == level.KIND:
        return f"пометить {level.SAID[p.arg.partition(' ')[0].strip('-')]}"
    key, _, value = p.arg.partition(" ")
    if key == "lab_day" and (day := _setting_value(value)) in WEEKDAY_KEYS:
        return f"день лаб — {WEEKDAY_SHORT[WEEKDAY_KEYS.index(day)]}"
    if key == "study_hide":  # a groupmate's hidden subjects from a file (study_files), in his words
        return escape(guest_settings.asked(key, guest_settings.shown(_setting_value(value))))
    return f"настройка {escape(key)} = {escape(value)}"


def yes_no(action_id: int) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text="✅ Да", callback_data=f"ia:{action_id}:y"),
            InlineKeyboardButton(text="✖ Нет", callback_data=f"ia:{action_id}:n")]


async def stored(ctx: AppContext, p: Proposed) -> int:
    return await ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, ?)",
                                (p.kind, p.arg, ctx.clock.now().isoformat()))


async def propose(ctx: AppContext, p: Proposed) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[yes_no(await stored(ctx, p))])


async def ask_button(ctx: AppContext, p: Proposed, text: str) -> InlineKeyboardButton:
    """One button under a message that asks before «Да / Нет» (a hint's «Следить»): pressed, the question and «Да /
    Нет» take its place (asked)."""
    return InlineKeyboardButton(text=text, callback_data=f"ia:{await stored(ctx, p)}:ask")


async def asked(ctx: AppContext, action_id: int) -> str | None:
    """The question an ask button leads to («<b>Следить?</b> …»); None: decided already."""
    row = await ctx.db.fetchone("SELECT kind, arg, state FROM chat_actions WHERE id = ?", (action_id,))
    if row is None or row["state"] != "pending":
        return None
    p = Proposed(row["kind"], row["arg"])
    return f"<b>{OWN[p.kind][2] if p.kind in OWN else 'Сделать?'}</b> {describe(p)}"


async def resolve(ctx: AppContext, action_id: int, accept: bool, *, instead: Proposed | None = None) -> str:
    """instead: what «Да» applies in place of the stored action — a part of it the code rebuilt (the Mini App's rows
    he kept, study_files.kept), never words of the screen."""
    # Read and decide in one transaction: of two quick taps only the first finds it pending and applies it.
    async with ctx.db.transaction():
        row = await ctx.db.fetchone("SELECT kind, arg, state FROM chat_actions WHERE id = ?", (action_id,))
        if row is None or row["state"] != "pending":
            return "<i>уже решено</i>"
        await ctx.db.execute("UPDATE chat_actions SET state = ? WHERE id = ?",
                             ("done" if accept else "cancelled", action_id))
    if not accept:
        return "<i>ок, ничего не меняю</i>"
    try:
        return await _apply(ctx, instead or Proposed(row["kind"], row["arg"]))
    except Exception:  # not applied: the button works again
        await ctx.db.execute("UPDATE chat_actions SET state = 'pending' WHERE id = ?", (action_id,))
        raise


async def _setting(ctx: AppContext, p: Proposed) -> str:
    key, _, raw = p.arg.partition(" ")
    value = validate_setting(key, _setting_value(raw))  # checked again: the list or the rules may have changed
    if rights.in_his_words(ctx, key):  # another person: in his words (text/guest_settings)
        said = guest_settings.shown(value) if isinstance(value, list | bool) else str(value)  # «вкл», never «True»
        if await ctx.kv.get(key) == value:
            return f"<i>{escape(guest_settings.unchanged(key, said, inline=True))}</i>"
        await save_setting(ctx, key, value)
        return f"✅ <i>{escape(guest_settings.changed(key, said, inline=True))}</i>"
    if await ctx.kv.get(key) == value:
        return f"<i>и так {escape(key)} = {escape(json.dumps(value, ensure_ascii=False))}</i>"
    notes = await save_setting(ctx, key, value)
    return "\n".join([f"✅ <i>{escape(key)} = {escape(json.dumps(value, ensure_ascii=False))}</i>", *notes])


async def _bundle(ctx: AppContext, p: Proposed) -> str:
    """Each part as its own «Да» would apply it; the class links together, with one my.itmo sync; all of it one
    journal group, so one /undo takes the whole «Да» back."""
    parts = bundle_parts(p)
    with one_group():
        lines = await memory.class_links(ctx, [q for q in parts if q.kind == "class_link"])
        lines += [await _apply(ctx, q) for q in parts if q.kind != "class_link"]
    return "\n".join(lines)


Apply = Callable[["AppContext", Proposed], Awaitable[str]]
Prepare = Callable[["AppContext", Proposed, str], Awaitable[Prepared]]
# A feature's own kinds (registered from its on_startup, never offered to the model): kind → (what «Да» does, how
# the question names it, the question's word)
OWN: dict[str, tuple[Apply, Callable[[Proposed], str], str]] = {}


def register(kind: str, apply: Apply, named: Callable[[Proposed], str], question: str = "Сделать?") -> None:
    OWN[kind] = (apply, named, question)

# «Да»: what each kind does; any other kind is a setting.
APPLY: dict[str, Apply] = {
    "done": done.apply,
    "move": moving.apply,
    "drop": drop.apply,
    "rename": rename.apply,
    level.KIND: level.apply,
    "same": drop.apply_same,
    "skip": skip.apply,
    "share": sharing.apply,
    "hide_lessons": memory.hide_lessons,
    "class_link": memory.class_link,
    "abbrev": memory.abbrev,
    "subjects_fix": subjects_fix.apply,
    "remember": memory.remember,
    "setting": _setting,
    "add_classes": classes.apply,
    "bundle": _bundle,
}


async def _as_is(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    return Prepared(proposed=p)


async def _prepare_setting(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    """The owner's setting as it is; another person's in his words («Поменять? утро — в 08:30»), a time of day only
    («sun 18:00» would make his morning weekly)."""
    key, _, raw = p.arg.partition(" ")
    if key in rights.PERSON_ONLY and not rights.is_person(ctx):  # a person's own word: the owner's chat has not it
        return Prepared(NOT_OFFERED)
    if not rights.in_his_words(ctx, key):
        return Prepared(proposed=p)
    flag = _setting_value(raw)
    if isinstance(flag, bool):  # «рынки — вкл», never «True»
        return Prepared(proposed=Proposed("setting", f"{key} {json.dumps(flag)}"),
                        closing=f"<b>Поменять?</b> {escape(guest_settings.asked(key, guest_settings.shown(flag)))}")
    value = str(flag)
    if key in guest_settings.TIMES:
        timed = guest_settings.time_of_day(value)
        if timed is None:
            return Prepared(f"Не поменял: {guest_settings.FORMATS[key]}.")
        value = timed
    return Prepared(proposed=Proposed("setting", f"{key} {json.dumps(value, ensure_ascii=False)}"),
                    closing=f"<b>Поменять?</b> {escape(guest_settings.asked(key, value))}")


# Before «Да / Нет», in this order: the model's words become the item, the classes, the rule they name; each step
# runs on what the one before left. A setting and a class link are proposed as they are.
PREPARE: dict[str, Prepare] = {
    "hide_lessons": memory.prepare_hide,
    "remember": memory.prepare_remember,
    "done": done.prepare,
    "skip": skip.prepare,
    "move": moving.prepare,
    "drop": drop.prepare,  # after move: «убери клк» comes from it as a drop
    "rename": rename.prepare,
    level.KIND: _as_is,  # the code's own card (chat.py), never the model's
    "share": sharing.prepare,
    "setting": _prepare_setting,
    "same": _as_is,
    "class_link": _as_is,
    "abbrev": _as_is,
    "subjects_fix": _as_is,
    "add_classes": _as_is,
    "bundle": _as_is,
}


async def _apply(ctx: AppContext, p: Proposed) -> str:
    if p.kind in OWN:
        return await OWN[p.kind][0](ctx, p)
    return await APPLY.get(p.kind, _setting)(ctx, p)


def offered(p: Proposed) -> bool:
    """The action is among another person's (_person_part): never the owner's my.itmo hide, chat or settings. The
    assistant asks it before prepare for another person; the owner has every action."""
    if p.kind in ("hide_lessons", "share"):
        return False
    return p.kind != "setting" or rights.chat_offers_person(p.arg.partition(" ")[0])


async def prepare(ctx: AppContext, proposed: Proposed | None, question: str) -> Prepared:
    """The proposal readied for «Да / Нет» (see Prepared); proposed may come back None (nothing fits), and then
    text says why."""
    text: str | None = None
    closing: str | None = None
    caught: list[str] = []
    if proposed is None and done.pasted_close(question):  # the model sees 14 days of plan only
        got = await done.prepare(ctx, Proposed("done", ""), question)
        if got.proposed is not None:  # found nothing: the model's own answer stands
            return got
    for kind, step in PREPARE.items():
        if proposed is None or proposed.kind != kind:
            continue
        got = await step(ctx, proposed, question)
        proposed = got.proposed
        text = got.text if got.text is not None else text
        closing = got.closing if got.closing is not None else closing
        caught = got.caught or caught
    return Prepared(text, proposed, closing, caught)
