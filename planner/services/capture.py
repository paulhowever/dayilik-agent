"""News sent to the chat with the bot («бот», the feed, his private chat) goes into the plan by itself.

The assistant's own call says whether the message is news (capture yes / maybe / no), where it belongs and the
plan lines in his style: no extra call to decide. yes: the lines go through the intake
as a message in that topic under the chat message's own id, so the journal group, /undo and the twins work as for
a pinned line; a note topic (it, work, me) keeps the whole message as the note. maybe: the answer carries
«📌 В план» and nothing is written before the press. The receipt is built here from the items really created —
the model never says «добавил» — and its «Не то» undoes that message's group. Off (asks_capture false): nothing
of this, the chat only answers. A guest (and the solo mode) gets here too, in his private chat: with no planner
group the receipt names no topic (line). An edit of a recorded message and a reply to its receipt:
services/capture_edits.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from html import escape
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner import guards
from planner.models import IncomingMessage, Item, ItemStatus, ItemType, Stage, stage_label
from planner.services import hints, parse_misses, plan_input, share, subjects
from planner.text import importance
from planner.text.dates import WEEKDAY_SHORT
from planner.text.repeat import describe
from planner.text.ru import clip
from planner.text.subjects import named_in
from planner.topics import ALIASES, NOTE_ROLES, PLAN_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.intake import Recorded

log = logging.getLogger(__name__)

FIELDS = ("capture", "capture_topic", "capture_lines")
MODES = ("yes", "maybe")
# Where news from the chat may go: the plan topics (docs, ритм and the chat itself never)
ROLES = PLAN_ROLES
DEFAULT_ROLE = "summary"
CAPTION_WORDS = {"зал": "gym", "универ": "itmo", "вуз": "itmo"}  # besides the topic names and their aliases
CAPTION_MARKERS = ("в", "во")  # «скан в итмо»
TAG_ONLY = ("it", "me")  # English words in a caption: a topic only as #it, #me
RECEIPT_LINES = 5
LOW_MARK = "не горит"  # a low deed in the receipt; lists show it by its place
TITLE_CHARS = 60
LINES_CHARS = 1500  # the model's lines for one message: a few deeds, not a plan of the month
OFFER_TEXT = "Похоже на дело. Записать в план?"
MANY_HINT = ("В этой квитанции несколько пунктов: дату, время или тему ответом не поправить. «Не то» уберёт все — "
             "тогда напиши дела по одному.")
UNDONE = "↩️ убрал"
WHICH = "Какой предмет?"  # under a study item without one
SHARE_ACTION, UNSHARE_ACTION = f"sh:{share.GROUPMATES}", f"un:{share.GROUPMATES}"  # services/share: one circle
SHARE_TO, SHARE_OFF = "→ группе", "✓ группе · убрать"
SHARED, TAKEN_BACK = "Теперь и группе", "Теперь только у тебя"
NOT_TAKEN, STILL_THERE = "Беседа не взяла, нажми ещё раз", "Из беседы не убралось, нажми ещё раз"
COURSE_WORK = "Это домашка курса: она у всех, но не твоими словами"
SUBJECT_ACTION = re.compile(r"s([0-9a-f]{10}|-)")  # «s<key>»: his subject (subjects.key), «s-»: none
NOTHING = "<i>записать нечего</i>"  # the press is answered before the work: the outcome goes in the message
KEPT_TOAST = "Уже в закрепе — не трогаю"
KEPT_TOAST_BOARD = "Уже в плане из другого сообщения — не трогаю"  # plan_source board: no pin to speak of
KEPT_TOAST_PERSON = "Пункт уже закрыт или записан другим сообщением — не трогаю"  # another person: no pin at all
# Another person's topics in his capture rules: plain words, none of the owner's (vacancies, the gym, hackathons)
PERSON_MEANING = {"itmo": "учёба группы: пары, дз, лабы и сроки по предметам", "gym": "спорт и тренировки",
                  "work": "работа", "it": "проекты", "fam": "семья", "me": "личное"}


def prompt_part(roles: tuple[str, ...] = ROLES) -> str:
    """The capture rules for the chat model. roles: where his news may go — the owner's forum topics by default (his
    text as it was); another person's (ctx.plan_roles: summary and what his features add) get neutral words."""
    if roles != ROLES:
        return _person_part(roles)
    said = ", ".join(ROLES)
    return f"""Запись в план (поля capture, capture_topic, capture_lines): бот сам ведёт его план, новости он \
кидает прямо сюда.
- capture = "yes", если он сообщает новость о деле, сроке, встрече или идею, которых ещё нет в плане выше \
(«выложили дз до 24.11», «в пт собес в 15:00», «идея: бот для зала»); "maybe", если не уверен, дело это или \
просто слова; "no" — вопрос, просьба, болтовня или то, что в плане уже есть;
- capture_topic — куда записать, одно из: {said} (itmo — учёба, gym — зал, work — работа и вакансии, it — \
проекты, хакатоны и идеи по IT, fam — семья, me — его личные идеи и желания, summary — всё остальное);
- capture_lines — строки плана в его стиле, по одной на дело, каждая с новой строки, коротко: «дз вычгем до \
24.11»; даты и время пиши так, как он написал, сам дни не считай;
- при "no" capture_topic и capture_lines — "";
- если в сообщении новость и вопрос («дз до 24.11, успею?»), заполни capture и ответь на вопрос в text; если \
вопроса нет, text = "": что записано, бот покажет сам;
- ты никогда не пишешь «добавил» или «записал»: это скажет бот, когда запишет. Инструмент вместе с записью не \
выбирай; действие — только done, drop или skip («сделал X и добавь Y»: done X и capture Y)."""


def _person_part(roles: tuple[str, ...]) -> str:
    """Another person's capture rules: his own topics in plain words, examples that are nobody's in particular; with
    summary alone there is no topic to choose."""
    if len(roles) == 1:
        where = f'всегда "{roles[0]}"'
    else:
        meant = ", ".join(f"{r} — {PERSON_MEANING.get(r, r)}" for r in roles if r != DEFAULT_ROLE)
        where = f"куда записать, одно из: {', '.join(roles)} ({meant}, {DEFAULT_ROLE} — всё остальное)"
    return f"""Запись в план (поля capture, capture_topic, capture_lines): бот сам ведёт его план, новости он \
кидает прямо сюда.
- capture = "yes", если он сообщает новость о деле, сроке, встрече или идею, которых ещё нет в плане выше \
(«сдать отчёт до 24.11», «в пт собес в 15:00», «идея: курс по питону»); "maybe", если не уверен, дело это или \
просто слова; "no" — вопрос, просьба, болтовня или то, что в плане уже есть;
- capture_topic — {where};
- capture_lines — строки плана в его стиле, по одной на дело, каждая с новой строки, коротко: «отчёт до 24.11»; \
даты и время пиши так, как он написал, сам дни не считай;
- при "no" capture_topic и capture_lines — "";
- если в сообщении новость и вопрос («отчёт до 24.11, успею?»), заполни capture и ответь на вопрос в text; если \
вопроса нет, text = "": что записано, бот покажет сам;
- ты никогда не пишешь «добавил» или «записал»: это скажет бот, когда запишет. Инструмент вместе с записью не \
выбирай; действие — только done, drop или skip («сделал X и добавь Y»: done X и capture Y)."""


@dataclass(frozen=True)
class Wanted:
    """The model's capture: yes or maybe, the plan topic and the lines (one per deed)."""

    mode: str
    topic: str
    lines: str


def from_answer(data: dict[str, Any], roles: tuple[str, ...] = ROLES, *, said: str = "") -> Wanted | None:
    """The capture the answer asks for, or None (no, or nothing to write). roles: where his news may go
    (ctx.plan_roles); the model's topic outside them is summary — a guest's «gym» or «work» is no topic of his.
    said: his message — a «maybe» on a plain deed for a named day («позвонить завтра») is a yes."""
    mode = str(data.get("capture") or "").strip().lower()
    if mode not in MODES:
        return None
    mode = guards.hedged_deed(mode, said)
    topic = str(data.get("capture_topic") or "").strip().lower()
    topic = ALIASES.get(topic, topic)
    topic = topic if topic in roles else DEFAULT_ROLE
    lines = "\n".join(" ".join(line.split()) for line in str(data.get("capture_lines") or "").splitlines()
                      if line.strip())[:LINES_CHARS]
    if not lines and topic not in NOTE_ROLES:
        return None
    return Wanted(mode, topic, lines)


def _caption_role(word: str, *, tagged: bool) -> str | None:
    role = CAPTION_WORDS.get(word) or ALIASES.get(word, word)
    if role not in ROLES or (word in TAG_ONLY and not tagged):
        return None
    return role


def caption_topic(caption: str) -> str | None:
    """A plan topic named in a file's caption explicitly — the whole caption («итмо», «зал»), a tag («#gym») or
    after «в» («скан в итмо») — or None: the file's model guesses it. A word in passing («лабораторная работа»)
    never counts, and «it» / «me» only as a tag."""
    words = re.findall(r"#?[\wё]+", caption.lower())
    if len(words) == 1:
        word = words[0]
        return _caption_role(word.lstrip("#"), tagged=word.startswith("#"))
    for prev, word in zip(["", *words], words, strict=False):
        if word.startswith("#"):
            role = _caption_role(word[1:], tagged=True)
        elif prev in CAPTION_MARKERS:
            role = _caption_role(word, tagged=False)
        else:
            continue
        if role is not None:
            return role
    return None


async def kept_toast(ctx: AppContext) -> str:
    """«Не то» on items another message took over (a pinned line, a later twin), or closed meanwhile."""
    if not ctx.forum:  # a private chat has no pin and no board
        return KEPT_TOAST_PERSON
    return KEPT_TOAST_BOARD if await plan_input.board(ctx) else KEPT_TOAST


async def gone_toast(ctx: AppContext, row: Any) -> str:
    """A reply to a receipt none of whose items is open: a dropped one is said so, with no word of a pin (it was
    taken off the plan, not taken over by a pinned line); closed or taken over, it is kept_toast's."""
    if any(i.status == ItemStatus.DROPPED for i in await _all_owned(ctx, row)):
        return "Уже убрал."
    return await kept_toast(ctx) + "."


async def enabled(ctx: AppContext) -> bool:
    return bool(await ctx.kv.get("asks_capture"))


async def record(ctx: AppContext, src: IncomingMessage, topic: str, lines: str, *, quiet: bool = False,
                 twins_in: Callable[[Item], bool] | None = None) -> Recorded:
    """The lines as a message of `topic` under src's id (a plain note keeps src's whole text). The model's lines
    are new text: the strikes of the original do not apply to them. quiet: no cards, no reaction on src.
    twins_in: only an item it takes counts as already in the plan (the groupmates' chat reads the answer)."""
    if topic in NOTE_ROLES and guards.note_in_his_words(src.text, lines):
        rec = await ctx.intake.capture(replace(src, topic=topic, reply_to_msg_id=None), quiet=quiet, twins_in=twins_in)
    else:
        rec = await ctx.intake.capture(replace(src, topic=topic, text=lines, struck=[], reply_to_msg_id=None),
                                       quiet=quiet, twins_in=twins_in)
    if rec.created:
        await ctx.metrics.note("capture", "recorded")
        # «со сроком N» in a guest's /users line, no content; never the owner's (his /status top stays his)
        if not ctx.runs_instance and any(i.start_at is not None for i in rec.created):
            await ctx.metrics.note("capture", "dated")
        await _subjects_from_text(ctx, rec, src.text, src.forward_from)
    return rec


async def _subjects_from_text(ctx: AppContext, rec: Recorded, text: str, origin: str | None = None) -> None:
    """A study item without a subject of his gets the one his whole message names: the model's line keeps the
    deed, not the subject's words around it. A summary item whose own line names his subject by
    its name or abbreviation («дз 2 по матану») is that subject's, in itmo; a subject's words alone («docker»)
    never move an item out of its topic. A forward from his teacher is that teacher's subject."""
    his = await subjects.names(ctx)
    if not his:
        return
    glossary = await subjects.glossary(ctx, moving=True)
    subject = (await subjects.guess(ctx, text, origin=origin)).subject
    study = subjects.STUDY_ROLE in await ctx.plan_roles()
    for i, item in enumerate(rec.created):
        if item.id is None or item.subject in his:
            continue
        if item.topic == subjects.STUDY_ROLE and subject:
            fields: dict[str, Any] = {"subject": subject}
        elif study and item.topic == "summary" and item.type != ItemType.NOTE \
                and (by_name := named_in(item.title, his, glossary)):
            fields = {"subject": by_name, "topic": subjects.STUDY_ROLE}
        else:
            continue
        rec.created[i] = await ctx.actions.update(item.id, actor="bot", group_id=rec.group_id,
                                                  **fields)  # «Не то» takes it back with the rest


# --- the receipt -----------------------------------------------------------------------------------------


def _day_text(day: date) -> str:
    return f"{WEEKDAY_SHORT[day.weekday()]} {day:%d.%m}"


def _when(ctx: AppContext, item: Item, *, whole: bool) -> str | None:
    """The day, «до» before a deadline's, with the hour a meeting starts. whole: with the hour of a deadline and the
    end, as a receipt says them: what the model read into the line and he did not say must be seen."""
    if item.start_at is None:
        return None
    local = ctx.clock.local(item.start_at)
    day, deadline = _day_text(local), item.type == ItemType.DEADLINE
    text = f"до {day}" if deadline else day
    if not item.all_day and (whole or not deadline):
        text += f" {local:%H:%M}"
    if whole and item.end_at is not None:
        end = ctx.clock.local(item.end_at)
        if end.date() != local.date():
            text += f" – {_day_text(end)}" + ("" if item.all_day else f" {end:%H:%M}")
        elif not item.all_day:
            text += f"–{end:%H:%M}"
    return text


def line(ctx: AppContext, item: Item, *, topic: bool = True, topic_name: bool = True,
         shorts: Mapping[str, str] | None = None) -> str:
    """📌 дз матан · до пн 24.11 · itmo; 📝 в it: «…»; 📌 как есть: «…» · summary (saved without the model).
    topic=False: the bare «дз матан · до пн 24.11» (an item named in a question). Without a planner group (a
    guest, the solo mode) there are no topics to name: «📌 дз матан · до пн 24.11», «📝 заметка: «…»».
    topic_name=False: no topic named (the groupmates' chat, the group feature)."""
    title = escape(clip(item.title, TITLE_CHARS, squash=True))
    named = ctx.owner.chat_id is not None and topic_name
    role = escape(item.topic or DEFAULT_ROLE) if named else ""
    rule = str(item.meta.get("rrule") or "")
    when = _when(ctx, item, whole=topic)
    if rule:  # a series says how often, not the date it starts at
        at = ctx.clock.local(item.start_at) if item.start_at and not item.all_day else None
        when = describe(rule) + (f" {at:%H:%M}" if at else "")
        first, today = (ctx.clock.local(item.start_at).date() if item.start_at else None), ctx.clock.today()
        if topic and first and first >= today:  # a receipt says when it starts; a question about a series does not
            when += " · первый раз " + ("сегодня" if first == today else _day_text(first))
        title = title if item.type == ItemType.NOTE or not topic else f"🔁 {title}"
    if not topic:
        return " · ".join([title, *([when] if when else [])])
    if item.type == ItemType.NOTE:
        return f"📝 в {role}: «{title}»" if role else f"📝 заметка: «{title}»"
    level = item.meta.get(importance.KEY)
    title = f"! {title}" if level == importance.HIGH else title  # «!» before the name
    low = [LOW_MARK] if level == importance.LOW else []
    if item.meta.get("fallback"):  # another person's dated by his reply: the day shows (the owner's as it was)
        dated = [when] if when and (rule or not ctx.forum) else []
        return f"📌 как есть: «{title}»" + "".join(f" · {x}" for x in [*dated, *([role] if role else []), *low])
    stage = [stage_label(item.stage)] if item.stage and item.stage != Stage.DO else []  # «сделать» goes unsaid
    said = (shorts or {}).get(item.subject or "")
    subject = [escape(said)] if said and said.lower() not in item.title.lower() else []  # «📌 яз · дз 2 · …»
    return "📌 " + " · ".join([*subject, title, *([when] if when else []), *stage, *([role] if role else []),
                             *low])


def strays(kept: list[Item], topic: str) -> list[Item]:
    """The matched items that live in another plan topic than the news asked for: offered to move there. summary
    holds everything, so nothing is moved into or out of it this way."""
    return [i for i in kept if topic != "summary" and i.topic not in (topic, "summary", None)
            and i.type != ItemType.NOTE]


def receipt_text(ctx: AppContext, created: list[Item], kept: list[Item], head: str | None = None,
                 topic: str | None = None, shorts: Mapping[str, str] | None = None) -> str:
    """topic: the one the news asked for; a matched item in another one is offered to move (its button: the
    caller's). Another person's stray lies in a topic that is none of his (an older version filed it): «в плане»."""
    rows = [line(ctx, i, shorts=shorts) for i in created]
    away = {i.id for i in strays(kept, topic)} if topic else set()
    rows += [f"☑️ уже есть в {escape(i.topic or '') if ctx.forum else 'плане'}: "
             f"«{escape(clip(i.title, TITLE_CHARS, squash=True))}» — перенести в {escape(topic or '')}?" if i.id in away
             else f"☑️ уже в плане: «{escape(clip(i.title, TITLE_CHARS, squash=True))}»" for i in kept]
    shown = rows[:RECEIPT_LINES]
    if len(rows) > RECEIPT_LINES:
        shown.append(f"и ещё {len(rows) - RECEIPT_LINES}")
    return "\n".join([*([head] if head else []), *shown])


def receipt_kb(capture_id: int, action: str) -> InlineKeyboardMarkup:
    text = "📌 В план" if action == "add" else "✖ Не то"
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text,
                                                                       callback_data=f"cap:{capture_id}:{action}")]])


def _share_row(capture_id: int, items: list[Item]) -> list[InlineKeyboardButton]:
    """«→ группе» when some study item among `items` is not theirs yet, «✓ группе · убрать» when some is: each does
    what it says, whatever the items are by then (a second tap, an edited message)."""
    study = [i for i in items if share.offered(i)]
    row = []
    if not all(share.marked(i) for i in study):
        row.append(InlineKeyboardButton(text=SHARE_TO, callback_data=f"cap:{capture_id}:{SHARE_ACTION}"))
    if any(share.marked(i) for i in study):
        row.append(InlineKeyboardButton(text=SHARE_OFF, callback_data=f"cap:{capture_id}:{UNSHARE_ACTION}"))
    return row


async def receipt_rows(ctx: AppContext, capture_id: int, items: list[Item]) -> list[list[InlineKeyboardButton]]:
    """The receipt's own buttons: «Не то» and, for the owner of a groupmates' chat, «→ группе»."""
    row = _share_row(capture_id, items) if await share.by_button(ctx) else []
    return [*receipt_kb(capture_id, "undo").inline_keyboard, *([row] if row else [])]


async def recorded_kb(ctx: AppContext, capture_id: int, items: list[Item]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=await receipt_rows(ctx, capture_id, items))


async def _insert(ctx: AppContext, src: IncomingMessage, state: str, topic: str, lines: str,
                  rec: Recorded | None = None) -> int:
    created, kept = _ids(rec)
    return await ctx.db.execute(
        "INSERT INTO captures (chat_id, thread_id, src_msg_id, src_topic, src_date, src_kind, topic, lines, text,"
        " state, group_id, item_ids, kept_ids, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (src.chat_id, src.thread_id, src.msg_id, src.topic or "bot", src.date.isoformat(), src.kind, topic, lines,
         src.text, state, rec.group_id if rec else None, created, kept, ctx.clock.now().isoformat()),
    )


def _ids(rec: Recorded | None) -> tuple[str, str]:
    """The receipt's items as JSON: created (undone by «Не то») and kept (already in the plan, only shown)."""
    if rec is None:
        return "[]", "[]"
    return json.dumps([i.id for i in rec.created]), json.dumps([i.id for i in rec.kept])


async def edit_receipt(ctx: AppContext, msg_id: int, text: str, *, chat_id: int, kb: InlineKeyboardMarkup | None = None
                ) -> None:
    """An edit of a receipt the owner may have deleted: the state is already changed, so it must not fail."""
    try:
        await ctx.tg.edit(msg_id, text, kb=kb, chat_id=chat_id)
    except LookupError:
        log.info("receipt %s is gone, not edited", msg_id)


async def send_receipt(ctx: AppContext, src: IncomingMessage, rec: Recorded, *, topic: str, lines: str = "",
                       head: str | None = None, extra: list[InlineKeyboardButton] | None = None,
                       to: tuple[int | None, int | None] | None = None, left: str = "") -> int | None:
    """The receipt under src: one line per item created, «Не то» to undo them. Lines that matched an open item
    are said as such; extra: the buttons that move those of another topic (one row each). Nothing when nothing
    was recorded. left: what is said under it of the lines that were not. to: (chat, thread) of a receipt away
    from src (src is a groupmate's message, recorded quietly: no cards there, so the receipt is always sent)."""
    if not rec.created and not rec.kept:
        return None
    text = receipt_text(ctx, rec.created, rec.kept, head, topic=topic if extra else None,
                        shorts=await subjects.shorts(ctx)) + (f"\n{left}" if left else "")
    where: dict[str, Any] = ({"chat_id": to[0], "thread_id": to[1]} if to is not None
                             else {"thread_id": src.thread_id, "reply_to": src.msg_id, "chat_id": src.chat_id})
    rows = [[b] for b in extra or []]
    if not rec.created:
        if to is None:
            plan_input.kept_receipt(ctx, src.chat_id, src.msg_id)
        return await ctx.tg.send(text, kb=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None, **where)
    capture_id = await _insert(ctx, src, "recorded", topic, lines, rec)
    rows = [*await receipt_rows(ctx, capture_id, rec.created), *rows]
    if await asks(ctx, rec.created):
        text += f"\n{WHICH}"
        rows = [*await question_rows(ctx, data=lambda a: f"cap:{capture_id}:{a}"), *rows]
    # a hint is his own: never spent on a groupmate's message recorded for him (to: a receipt away from src)
    line, button = (await hints.hint(ctx, "receipt", hints.Occasion(src.text or "", tuple(rec.created), src.kind))
                    if to is None else ("", None))
    if line:
        text += f"\n\n{line}"
    if button is not None:
        rows.append([button])
    try:
        msg_id = await ctx.tg.send(text, kb=InlineKeyboardMarkup(inline_keyboard=rows), **where)
    except Exception:
        await hints.give_back(ctx, button, line)  # a hint or offer on a receipt that never went out is not spent
        raise
    await ctx.db.execute("UPDATE captures SET bot_msg_id = ? WHERE id = ?", (msg_id, capture_id))
    return msg_id


NO_SUBJECT = "no_subject"  # meta: «без предмета» answered the question; it is not asked about again


def unclear(items: list[Item]) -> list[Item]:
    """The study items without a subject nobody said «без предмета» of: what «какой предмет?» asks about."""
    return [i for i in items if i.topic == subjects.STUDY_ROLE and not i.subject and i.type != ItemType.NOTE
            and not i.meta.get(NO_SUBJECT)]


async def asks(ctx: AppContext, created: list[Item]) -> bool:
    """«Какой предмет?» under the receipt: a study item the code could not tell the subject of, his or a
    groupmate's, one code; the item is recorded already, the question holds nothing."""
    return bool(unclear(created)) and bool(await subjects.names(ctx))


async def question_rows(ctx: AppContext, *, data: Callable[[str], str]) -> list[list[InlineKeyboardButton]]:
    """«Какой предмет?»: all the subjects as he writes them and «без предмета» (no guesses, no
    «другое»); data makes a button's callback data of its action (s<key>, s-): a key, not a place in his list, which
    a refresh of the layer or a /hide may shift before the press."""
    shorts = await subjects.shorts(ctx)
    rows = [[InlineKeyboardButton(text=shorts.get(n, n), callback_data=data(f"s{subjects.key(n)}"))]
            for n in await subjects.names(ctx)]
    rows.append([InlineKeyboardButton(text="без предмета", callback_data=data("s-"))])
    return rows


async def answer_subject(ctx: AppContext, row: Any, action: str) -> str | None:
    """The answer to «какой предмет?» (s<key>, s-) for the receipt's items still without one; the one a forward came
    from is remembered with the subject (services/subjects.remember_sender). The toast; None: a stale button (no
    subject of his has that key now)."""
    owned = await owned_items(ctx, row)
    pick = action.removeprefix("s")
    name = next((n for n in await subjects.names(ctx) if subjects.key(n) == pick), None)
    if not owned or (pick != "-" and name is None):
        return None
    for item in unclear(owned):
        assert item.id is not None
        if name is None:  # the question is answered: a reply under the receipt is the chat's again
            await ctx.actions.update(item.id, actor="user", group_id=row["group_id"],
                                     meta={**item.meta, NO_SUBJECT: True})
            continue
        await ctx.actions.update(item.id, actor="user", group_id=row["group_id"], subject=name)
        if origin := item.meta.get("forward_from"):
            await subjects.remember_sender(ctx, str(origin), name)
    return "Без предмета" if name is None else "Записал"


async def _asked_press(ctx: AppContext, row: Any, action: str, *, chat_id: int, msg_id: int) -> str:
    """A button of «какой предмет?» under his receipt: a subject or «без предмета» answers it and the receipt says
    the subject; «другое» of an older receipt lists them all."""
    capture_id = row["id"]
    owned = await owned_items(ctx, row)
    if not owned:
        return "Устарело"
    if action == "all":
        rows = await question_rows(ctx, data=lambda a: f"cap:{capture_id}:{a}")
        rows += await receipt_rows(ctx, capture_id, owned)
        await edit_receipt(ctx, msg_id, f"{await _receipt_now(ctx, row)}\n{WHICH}", chat_id=chat_id,
                           kb=InlineKeyboardMarkup(inline_keyboard=rows))
        return "Все предметы"
    toast = await answer_subject(ctx, row, action)
    if toast is None:
        return "Устарело"
    await edit_receipt(ctx, msg_id, await _receipt_now(ctx, row), chat_id=chat_id,
                       kb=await recorded_kb(ctx, capture_id, await owned_items(ctx, row)))
    return toast


async def set_share(ctx: AppContext, row: Any, on: bool) -> str | None:
    """The receipt's study items shared with the groupmates or taken back (the closed ones too: their lines are there):
    what to say. None: nothing to share here."""
    items = await owned_items(ctx, row) if on else await _all_owned(ctx, row)
    study = [i for i in items if (share.offered(i) if on else i.topic == "itmo" or share.marked(i))]
    if not items or not await share.by_button(ctx):
        return None
    if study and not await share.put(ctx, study, on):
        return NOT_TAKEN if on else STILL_THERE
    if any(share.can(i) and i.meta.get("hw") for i in items):
        return COURSE_WORK
    return (SHARED if on else TAKEN_BACK) if study else None


async def _share_press(ctx: AppContext, row: Any, on: bool, *, chat_id: int, msg_id: int, html: str,
                       kb: InlineKeyboardMarkup | None) -> str:
    """«→ группе» / «✓ группе · убрать»: the message and its other buttons stay as they are."""
    toast = await set_share(ctx, row, on)
    if toast is None or toast == STILL_THERE:  # the same button again
        return toast or "Устарело"
    await ctx.metrics.note("capture", "share" if on else "unshare")
    owned = await owned_items(ctx, row)
    if kb is None:
        rows = await receipt_rows(ctx, row["id"], owned)
    else:
        ours = {f"cap:{row['id']}:{a}" for a in (SHARE_ACTION, UNSHARE_ACTION)}
        new = [_share_row(row["id"], owned) if any(b.callback_data in ours for b in r) else r
               for r in kb.inline_keyboard]
        rows = [r for r in new if r]
    await edit_receipt(ctx, msg_id, html, chat_id=chat_id, kb=InlineKeyboardMarkup(inline_keyboard=rows))
    return toast


async def _receipt_now(ctx: AppContext, row: Any) -> str:
    kept = [i for i in [await ctx.items.get(int(n)) for n in json.loads(row["kept_ids"] or "[]")] if i is not None]
    return receipt_text(ctx, await owned_items(ctx, row), kept, shorts=await subjects.shorts(ctx))


async def offer(ctx: AppContext, src: IncomingMessage, wanted: Wanted, html: str) -> int:
    """maybe: the answer with «📌 В план»; nothing is written before the press."""
    capture_id = await _insert(ctx, src, "offered", wanted.topic, wanted.lines)
    msg_id = await ctx.tg.send(html or OFFER_TEXT, thread_id=src.thread_id, reply_to=src.msg_id,
                               chat_id=src.chat_id, kb=receipt_kb(capture_id, "add"))
    await ctx.db.execute("UPDATE captures SET bot_msg_id = ? WHERE id = ?", (msg_id, capture_id))
    return msg_id


# --- buttons and replies ---------------------------------------------------------------------------------


def lock(ctx: AppContext) -> asyncio.Lock:
    return ctx.extras.setdefault("capture_lock", asyncio.Lock())  # two taps never record or undo twice


def _src(row: Any) -> IncomingMessage:
    return IncomingMessage(chat_id=row["chat_id"], msg_id=row["src_msg_id"], thread_id=row["thread_id"],
                           date=datetime.fromisoformat(row["src_date"]), text=row["text"], kind=row["src_kind"],
                           topic=row["src_topic"])


async def owned_items(ctx: AppContext, row: Any) -> list[Item]:
    """The receipt's items still recorded under its message (a twin pinned later in summary took the rest)."""
    return [i for i in await _all_owned(ctx, row) if i.is_open]


async def _all_owned(ctx: AppContext, row: Any) -> list[Item]:
    """The closed ones too."""
    items = [await ctx.items.get(int(i)) for i in json.loads(row["item_ids"] or "[]")]
    return [i for i in items if i is not None
            and (i.source_chat_id, i.source_msg_id) == (row["chat_id"], row["src_msg_id"])]


async def last_recorded(ctx: AppContext, *, since: datetime) -> list[Item]:
    """The one item of the newest receipt since `since` still recorded under it, or nothing (none, several)."""
    row = await ctx.db.fetchone("SELECT * FROM captures WHERE state = 'recorded' AND created_at >= ?"
                                " ORDER BY id DESC LIMIT 1", (since.isoformat(),))
    owned = await owned_items(ctx, row) if row is not None else []
    return owned if len(owned) == 1 else []


def _refusal(row: Any, action: str, msg_id: int | None) -> str | None:
    """The toast for a press that cannot act on this capture (gone, an unknown action, under another message than
    its own — a button of a base since forgotten, whose ids start again; none saved yet is no refusal —, already
    decided), else None. The one rule for the quick look (blocked) and for press() itself under the lock."""
    asked = action in ("all", SHARE_ACTION, UNSHARE_ACTION) or SUBJECT_ACTION.fullmatch(action) is not None
    if row is None or (action not in ("add", "undo") and not asked):
        return "Устарело"
    if msg_id is not None and row["bot_msg_id"] is not None and row["bot_msg_id"] != msg_id:
        return "Устарело"
    if action == "add" and row["state"] != "offered":
        return "Уже записано" if row["state"] == "recorded" else "Устарело"
    if action == "undo" and row["state"] != "recorded":
        return "Уже убрал"
    if asked and row["state"] != "recorded":
        return "Устарело"
    return None


async def capture_row(ctx: AppContext, capture_id: int) -> Any:
    return await ctx.db.fetchone("SELECT * FROM captures WHERE id = ?", (capture_id,))


async def receipt_row(ctx: AppContext, chat_id: int, bot_msg_id: int) -> Any:
    """The recorded capture whose receipt is bot_msg_id in chat_id. A groupmate's news keeps the groupmates' chat
    as its own, but its receipt is in his planner chat: looked up there too, his own
    message's receipt first."""
    chats = [chat_id]
    if ctx.group_chat is not None and chat_id == ctx.owner.chat_id:
        chats.append(ctx.group_chat)
    marks = ", ".join("?" * len(chats))
    return await ctx.db.fetchone(f"SELECT * FROM captures WHERE chat_id IN ({marks}) AND bot_msg_id = ?"
                                 " AND state = 'recorded' ORDER BY chat_id = ? DESC, id DESC LIMIT 1",
                                 (*chats, bot_msg_id, chat_id))


async def blocked(ctx: AppContext, capture_id: int, action: str, *, msg_id: int | None = None) -> str | None:
    """The toast for a press that cannot act, else None: a quick look before the slow press(), so the handler
    answers Telegram first and never edits from a stale snapshot. msg_id: the message the button is under."""
    row = await capture_row(ctx, capture_id)
    toast = _refusal(row, action, msg_id)
    if toast is None and action == "undo" and not await owned_items(ctx, row):
        return await kept_toast(ctx)  # the receipt stays: its items live in the pinned plan now
    return toast


async def press(ctx: AppContext, capture_id: int, action: str, *, chat_id: int, msg_id: int, html: str,
                topic: str | None = None, kb: InlineKeyboardMarkup | None = None) -> str:
    """cap:<id>:add (record an offered capture), cap:<id>:undo («Не то»), the answers to «какой предмет?»
    (cap:<id>:s<key>, s-, all) and «→ группе» (cap:<id>:sh:<circle>, un:; kb: the message's buttons now). Returns
    the toast; the message is edited: the receipt joins the answer, says the subject, or «↩️ убрал». topic (undo):
    only the items still there are taken back (the groupmates' chat); the receipt then holds the rest."""
    async with lock(ctx):
        row = await capture_row(ctx, capture_id)
        toast = _refusal(row, action, msg_id)  # read again under the lock: a concurrent press may have decided it
        if toast is not None:
            return toast
        if action in (SHARE_ACTION, UNSHARE_ACTION):
            return await _share_press(ctx, row, action == SHARE_ACTION, chat_id=chat_id, msg_id=msg_id, html=html,
                                      kb=kb)
        if action not in ("add", "undo"):
            return await _asked_press(ctx, row, action, chat_id=chat_id, msg_id=msg_id)
        if action == "add":
            src = _src(row)
            rec = await record(ctx, src, row["topic"], row["lines"])
            created, kept = _ids(rec)
            await ctx.db.execute("UPDATE captures SET state = 'recorded', group_id = ?, item_ids = ?, kept_ids = ?"
                                 " WHERE id = ?", (rec.group_id, created, kept, capture_id))
            if not rec.created and not rec.kept:
                await edit_receipt(ctx, msg_id, f"{html}\n\n{NOTHING}", chat_id=chat_id)
                return "Записать нечего"
            text = receipt_text(ctx, rec.created, rec.kept, shorts=await subjects.shorts(ctx))
            kb = await recorded_kb(ctx, capture_id, rec.created) if rec.created else None
            await edit_receipt(ctx, msg_id, f"{html}\n\n{text}", kb=kb, chat_id=chat_id)
            if rec.created or rec.kept:  # his message in summary or itmo quoted in «бот» (plan_input) goes now
                await plan_input.on_recorded(ctx, row["chat_id"], row["src_msg_id"])
            return "Записал" if rec.created else "Уже в плане"
        if not await undo_capture(ctx, row, topic=topic):
            return await kept_toast(ctx)  # the receipt stays: its items live in the pinned plan now
        await ctx.metrics.note("capture", "wrong")
        await parse_misses.keep(ctx, row, "wrong")
        if topic is not None and (left := await owned_items(ctx, row)):  # of another topic: still his
            await edit_receipt(ctx, msg_id, await _receipt_now(ctx, row), chat_id=chat_id,
                               kb=await recorded_kb(ctx, capture_id, left))
        else:
            await edit_receipt(ctx, msg_id, UNDONE, chat_id=chat_id)
        return "Убрал"


async def undo_capture(ctx: AppContext, row: Any, *, topic: str | None = None) -> bool:
    """Take back what the message recorded: its whole group, or only the items still under it. The stored
    message stops being a plan or note message (it is the chat again: the assistant no longer reads it as a note).
    False, with nothing changed, when no item is left under it (all taken by a pinned line or closed). topic: only
    the items in it; with others left the capture stays recorded, theirs."""
    everything = await owned_items(ctx, row)
    owned = [i for i in everything if topic in (None, i.topic)]
    if not owned:
        return False
    total = len(json.loads(row["item_ids"] or "[]"))
    if row["group_id"] and len(owned) == total:
        await ctx.actions.undo(group_id=row["group_id"])
    else:
        for item in owned:
            assert item.id is not None
            await ctx.actions.undo(group_id=row["group_id"], item_id=item.id)
    for item in owned:  # created by a later edit of the message: not in the group, taken back by hand
        assert item.id is not None
        after = await ctx.items.get(item.id)
        if after is not None and after.is_open:
            await ctx.actions.drop(item.id)
    if len(owned) < len(everything):
        return True
    await ctx.db.execute("UPDATE captures SET state = 'undone' WHERE id = ?", (row["id"],))
    await ctx.db.execute("UPDATE messages SET topic = ? WHERE chat_id = ? AND msg_id = ?",
                         (row["src_topic"], row["chat_id"], row["src_msg_id"]))
    return True


async def follow_move(ctx: AppContext, item: Item) -> None:
    """An item moved to another topic (services/chat_actions.move): when it is the one deed its chat message
    recorded, the message is a message of that topic now and an edit of it asks anew there."""
    if item.source_chat_id is None or item.source_msg_id is None or not item.topic:
        return
    row = await ctx.db.fetchone("SELECT * FROM captures WHERE chat_id = ? AND src_msg_id = ? AND state = 'recorded'"
                                " ORDER BY id DESC LIMIT 1", (item.source_chat_id, item.source_msg_id))
    if row is None or [i.id for i in await owned_items(ctx, row)] != [item.id]:
        return
    await ctx.db.execute("UPDATE captures SET topic = ? WHERE id = ?", (item.topic, row["id"]))
    await ctx.db.execute("UPDATE messages SET topic = ? WHERE chat_id = ? AND msg_id = ?",
                         (item.topic, item.source_chat_id, item.source_msg_id))
