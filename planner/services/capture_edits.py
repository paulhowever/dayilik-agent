"""An edit of a chat message whose news is in the plan, and a reply to its receipt (services/capture).

The edit asks the chat model again (services/assistant.capture_again), so this flow lives apart from capture: the
assistant imports capture, and capture no longer imports the assistant back.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import replace
from datetime import date, datetime
from html import escape
from typing import TYPE_CHECKING

from planner.services import assistant, chat_actions, reminders, share, subjects
from planner.services.capture import (
    MANY_HINT, SHARED, UNDONE, WHICH, answer_subject, asks, capture_row, edit_receipt, enabled, gone_toast,
    lock, owned_items, receipt_row, receipt_text, recorded_kb, set_share, undo_capture,
)
from planner.services.replies import UNDO_WORDS, claim, mark_handled, reply_to_card
from planner.models import ItemType
from planner.text import importance
from planner.text.dates import TimeInput, parse_date_input, parse_time_input
from planner.text.deeds import is_plain_note
from planner.topics import NOTE_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage, Item

log = logging.getLogger(__name__)

SUBJECT_WORDS = 20  # «допиши, что это по предмету «матан»»; a longer reply is a question
# A reply to «какой предмет?» the code could not read: the same question again, no model
ASK_AGAIN = f"🤔 Не понял предмет. {WHICH} Нажми под квитанцией или напиши по-другому: «это по …»."
# Only a reply in a subject's form is asked again when the code cannot read it; «готово», «спасибо» are the chat's
SUBJECT_FORM = re.compile(r"^(?:это\s+)?(?:по|про)\b|^предмет")
NO_SUBJECT_WORDS = frozenset({"без предмета", "нет предмета", "никакой"})
# «и группе», «отправь группе», «для группы тоже»: the whole reply, else it is the chat's («группе это не надо»)
SHARE_RE = re.compile(r"(?:(?:и|ещ[её]|а также|давай|го|да|отправь|отправим|скинь|скинем|кинь|покажи|для)\s+)*"
                      r"групп(?:е|ы)(?:\s+(?:тоже|отправь|скинь|кинь|покажи))?[\s.!]*")
NOT_STUDY = "Группе уходит только учёба — дела из itmo. Ответь на квитанцию «в itmo», и будет кнопка."
# A file's answer keeps its files in pending_inputs under this kind (features/media/vision; it has no handler in
# ctx.pending_handlers, so any other reply under it goes its usual way); FILE_AGAIN: ctx.extras, the media feature's
# async (ctx, pending, msg) that reads those files once more
FILE_PENDING = "file"
FILE_AGAIN = "media:file_again"
FILE_AGAIN_RE = re.compile(r"\bне\s+увидел|\bещ[её]\s+раз\b", re.I)
EDIT_LOCKS = 100  # «Не то» on items a pinned line took over (or already closed)
# Another person's edit of a recorded message while the model cannot read it: said once for that message, with the
# reason and when to try again (assistant.GUEST_DOWN); a date or a time under the receipt is read by code meanwhile
EDIT_DOWN = ("Правку не разобрал — {why}. Пункт прежний: поправь сообщение {later} или ответь на квитанцию датой или "
             "временем.")
# Another person's edit of a message older than his line snapshot (housekeeping, 30 days): nothing is read again
EDIT_OLD = ("Этому сообщению больше 30 дней — правку не разбираю, план прежний. Дату или время поменяет ответ на "
            "квитанцию.")


# --- an edit of a recorded message --------------------------------------------------------------------------


async def on_edit(ctx: AppContext, msg: IncomingMessage) -> bool:
    """An edit of a chat message whose news is in the plan: the lines are asked anew (a note topic keeps the new
    text, no model) and run as an edit of that message, so a changed line updates its item and a deed edited out
    is dropped; the receipt shows the result in place. False: nothing of this message is recorded (offered,
    undone by «Не то», or never news) — such edits are ignored, as before. Not news any more: nothing changes."""
    row = await ctx.db.fetchone("SELECT * FROM captures WHERE chat_id = ? AND src_msg_id = ? AND state = 'recorded'"
                                " ORDER BY id DESC LIMIT 1", (msg.chat_id, msg.msg_id))
    if row is None or not await enabled(ctx):
        return False
    async with _edit_lock(ctx, msg):  # quick edits one after another: an older text's slow answer never lands last
        return await _reparse(ctx, msg, row["id"])


def _edit_lock(ctx: AppContext, msg: IncomingMessage) -> asyncio.Lock:
    locks: dict[tuple[int, int], asyncio.Lock] = ctx.extras.setdefault("capture_edit_locks", {})
    if len(locks) > EDIT_LOCKS:
        for key in [k for k, v in locks.items() if not v.locked()]:
            del locks[key]
    return locks.setdefault((msg.chat_id, msg.msg_id), asyncio.Lock())


async def _tell_once(ctx: AppContext, msg: IncomingMessage, said: str) -> None:
    """`said` under the edited message, once per message (quick edits one after another say it once)."""
    told: dict[tuple[int, int], None] = ctx.extras.setdefault("edit_down_told", {})
    key = (msg.chat_id, msg.msg_id)
    if key in told:
        return
    told[key] = None
    while len(told) > EDIT_LOCKS:
        del told[next(iter(told))]
    await ctx.tg.send(said, thread_id=msg.thread_id, reply_to=msg.msg_id, chat_id=msg.chat_id)


async def _reparse(ctx: AppContext, msg: IncomingMessage, capture_id: int) -> bool:
    row = await capture_row(ctx, capture_id)
    if row["state"] != "recorded":
        return True
    if " ".join(msg.text.split()) == " ".join(str(row["text"]).split()):
        return True
    if await ctx.intake.forgotten(msg):
        await _tell_once(ctx, msg, EDIT_OLD)
        return True
    topic = row["topic"]
    if topic in NOTE_ROLES and is_plain_note(msg.text, msg.text):  # an edit that adds a date asks the model again
        lines = msg.text
    else:
        own = frozenset(i.id for i in await ctx.items.by_source(msg.chat_id, msg.msg_id) if i.id is not None)
        wanted = await assistant.capture_again(ctx, msg, own)
        if isinstance(wanted, assistant.Down):  # another person's edit the model could not read: the item stays
            why, later = assistant.why_down(wanted.reason), assistant.later_of(wanted.reason)
            await _tell_once(ctx, msg, EDIT_DOWN.format(why=why, later=later))
            return True
        if wanted is None or not wanted.lines:
            log.info("edited message %s is not news any more: the plan is left as it is", msg.msg_id)
            return True
        lines = wanted.lines
    async with lock(ctx):
        row = await capture_row(ctx, row["id"])  # «Не то» may have been pressed during the model call
        if row["state"] != "recorded":
            return True
        rec = await ctx.intake.recapture(replace(msg, topic=topic, text=lines, struck=[], reply_to_msg_id=None))
        owned = [i for i in await ctx.items.by_source(msg.chat_id, msg.msg_id) if i.is_open]
        kept_ids = dict.fromkeys([*json.loads(row["kept_ids"] or "[]"), *(i.id for i in rec.kept if i.id is not None)])
        kept = [k for k in [await ctx.items.get(int(i)) for i in kept_ids] if k is not None and k.is_open]
        await ctx.db.execute("UPDATE captures SET text = ?, lines = ?, item_ids = ?, kept_ids = ?, state = ?"
                             " WHERE id = ?",
                             (msg.text, lines, json.dumps([i.id for i in owned]), json.dumps(list(kept_ids)),
                              "recorded" if owned else "undone", row["id"]))
        if not owned:  # nothing left under it: the chat again, as after «Не то»
            await ctx.db.execute("UPDATE messages SET topic = ? WHERE chat_id = ? AND msg_id = ?",
                                 (row["src_topic"], msg.chat_id, msg.msg_id))
        if row["bot_msg_id"] is None:
            return True
        if not owned:
            await edit_receipt(ctx, row["bot_msg_id"], receipt_text(ctx, [], kept) if kept else UNDONE,
                               chat_id=msg.chat_id)
        else:
            shorts = await subjects.shorts(ctx)
            await edit_receipt(ctx, row["bot_msg_id"], receipt_text(ctx, owned, kept, shorts=shorts),
                               kb=await recorded_kb(ctx, row["id"], owned), chat_id=msg.chat_id)
    return True


async def _file_again(ctx: AppContext, msg: IncomingMessage) -> bool:
    """«проверь ещё раз», «не увидел пятницу» under the answer to a file: the same files are read again with his
    words as the caption. False: no such answer or other words."""
    again = ctx.extras.get(FILE_AGAIN)
    if again is None or msg.reply_to_msg_id is None or not FILE_AGAIN_RE.search(msg.text) \
            or reminders.wants_reminder(msg.text):
        return False
    pending = await ctx.pending.get(msg.chat_id, msg.reply_to_msg_id)
    if pending is None or pending.kind != FILE_PENDING or not await enabled(ctx):
        return False
    if await claim(ctx, msg):
        await again(ctx, pending, msg)
    return True


async def _share_reply(ctx: AppContext, msg: IncomingMessage, reply_id: int) -> bool:
    """«и группе» under a receipt is the tap of its button, for all its study items."""
    await mark_handled(ctx, msg)
    where = {"thread_id": msg.thread_id, "reply_to": msg.msg_id, "chat_id": msg.chat_id}
    async with lock(ctx):
        row = await receipt_row(ctx, msg.chat_id, reply_id)
        owned = await owned_items(ctx, row) if row is not None else []
        if row is None or not owned:
            await ctx.tg.send("Уже убрал." if row is None else await gone_toast(ctx, row), **where)
            return True
        said = await set_share(ctx, row, True)
        if said != SHARED:
            await ctx.tg.send(f"{said}." if said else NOT_STUDY, **where)
            return True
        await ctx.metrics.note("capture", "share")
        owned = await owned_items(ctx, row)
        kept = [k for k in [await ctx.items.get(int(i)) for i in json.loads(row["kept_ids"] or "[]")] if k]
        await edit_receipt(ctx, row["bot_msg_id"], receipt_text(ctx, owned, kept, shorts=await subjects.shorts(ctx)),
                           kb=await recorded_kb(ctx, row["id"], owned), chat_id=msg.chat_id)
    return True


NOTE_NO_LEVEL = "У заметки нет важности: она не дело и в списки не попадает."
LEVEL_SAID = {importance.HIGH: "Отметил: важное.", importance.LOW: "Отметил: не горит.", "": "Отметил: обычное."}


async def set_level(ctx: AppContext, item: Item, level: str) -> None:
    """The item's level in the journal (/undo puts the old one back); "": ordinary, the key goes."""
    assert item.id is not None
    meta = {k: v for k, v in item.meta.items() if k != importance.KEY}
    if level:
        meta[importance.KEY] = level
    if meta != item.meta:
        await ctx.actions.update(item.id, action="importance", meta=meta)


def _when(text: str, today: date) -> tuple[date | None, TimeInput | None] | None:
    """What a reply names: a day, a time, or a day and a time («пн 18:30»); None: neither. The day is the one being
    set, so today's weekday is the next one (as on a card)."""
    day, ti = parse_date_input(text, today, ahead=True), parse_time_input(text)
    if day is not None or ti is not None:
        return day, ti
    head, _, tail = text.rpartition(" ")
    day, ti = parse_date_input(head, today, ahead=True), parse_time_input(tail)
    return (day, ti) if day is not None and ti is not None and not ti.all_day else None


def _already(ctx: AppContext, item: Item, day: date | None, ti: TimeInput | None) -> str | None:
    """What the item already is, if the reply's day and time change nothing («Уже на 09.11: ничего не менял.")."""
    if item.start_at is None:
        return None
    start = ctx.clock.local(item.start_at)
    said = []
    if day is not None:
        if start.date() != day:
            return None
        said.append(f"на {day:%d.%m}")
    if ti is not None:
        end = ctx.clock.local(item.end_at).time() if item.end_at else None
        if item.all_day != ti.all_day or (not ti.all_day and (start.time() != ti.start or end != ti.end)):
            return None
        said.append("весь день" if ti.all_day else f"в {ti.start:%H:%M}")
    return " ".join(said)


async def _set_when(ctx: AppContext, item_id: int, day: date, ti: TimeInput) -> None:
    """A day and a time in one journal group (one /undo): the day's own start, then the time's."""
    assert ti.start is not None  # a timed reply, never «весь день»
    start = datetime.combine(day, ti.start, tzinfo=ctx.clock.tz)
    end = datetime.combine(day, ti.end, tzinfo=ctx.clock.tz) if ti.end else None
    await ctx.actions.update(item_id, action="set_time", start_at=start, end_at=end, all_day=False)


async def on_reply(ctx: AppContext, msg: IncomingMessage) -> bool:
    """A reply to a receipt: with one item a date, a time or «отмена» works as on a card, a topic («в itmo», «это
    учёба») moves it there and «без даты» takes its date off, a subject of his classes («это по общему
    обучению») becomes its subject, in itmo; with several it gets a hint. Under «какой предмет?» a short reply is
    the answer for all its items, one it cannot read asks again, by code. «проверь ещё
    раз» under a file's answer reads the file again (_file_again). Anything else (or a receipt already undone) is a
    question for the chat model: False."""
    reply_id = msg.reply_to_msg_id
    if reply_id is None:
        return False
    if await _file_again(ctx, msg):
        return True
    first = await receipt_row(ctx, msg.chat_id, reply_id)
    if first is None:
        return False
    text = msg.text.strip().lower()
    if SHARE_RE.fullmatch(text) and await share.by_button(ctx):
        return await _share_reply(ctx, msg, reply_id)
    undo = text in UNDO_WORDS
    level = None if undo else importance.answer(text)  # «важно», «не горит», «обычное»
    when = None if undo or level is not None else _when(text, ctx.clock.today())
    dated = when is not None
    moved = None if undo or dated or level is not None else chat_actions.move_asked(text)
    # another person's chat: a topic he does not have (ctx.plan_roles) moves nothing, «без даты» with it still works
    stray = moved is not None and moved[0] is not None and moved[0] not in await ctx.plan_roles()
    if stray and moved is not None:
        moved = (None, True) if moved[1] else None
    short = len(text.split()) <= SUBJECT_WORDS
    plain = short and not (undo or dated or moved or stray or level is not None)
    # «а это сложное?» under the question is a question for the model, not the subject
    asking = plain and "?" not in text and await asks(ctx, await owned_items(ctx, first))
    none = asking and text.strip(" .!") in NO_SUBJECT_WORDS  # typed as the button says
    subject = None if not plain or none else (await subjects.guess(ctx, text)).subject if asking \
        else await subjects.named(ctx, text)
    where = {"thread_id": msg.thread_id, "reply_to": msg.msg_id, "chat_id": msg.chat_id}
    if stray and not moved:  # «в работу» from him: what he has instead, by code (no model, nothing changes)
        await mark_handled(ctx, msg)
        await ctx.tg.send(await chat_actions.no_topic(ctx), **where)
        return True
    if not (undo or moved or dated or subject or none or level is not None):
        if asking and SUBJECT_FORM.search(text):
            await mark_handled(ctx, msg)
            await ctx.tg.send(ASK_AGAIN, **where)
            return True
        return False
    await mark_handled(ctx, msg)
    async with lock(ctx):  # read again: «Не то» may have been pressed meanwhile
        row = await receipt_row(ctx, msg.chat_id, reply_id)
        if row is None:
            await ctx.tg.send("Уже убрал.", **where)
            return True
        owned = await owned_items(ctx, row)
        if asking and (subject or none) and await asks(ctx, owned):  # the question's answer: its items only
            await answer_subject(ctx, row, f"s{subjects.key(subject)}" if subject else "s-")
            await ctx.metrics.note("capture", "reply")
            await ctx.tg.send(f"📚 предмет: {escape(subject)}" if subject else "Без предмета", **where)
            owned = await owned_items(ctx, row)
            kept = [k for k in [await ctx.items.get(int(i)) for i in json.loads(row["kept_ids"] or "[]")] if k]
            text = receipt_text(ctx, owned, kept, shorts=await subjects.shorts(ctx))
            await edit_receipt(ctx, row["bot_msg_id"], text, kb=await recorded_kb(ctx, row["id"], owned),
                               chat_id=msg.chat_id)
            return True
        if len(owned) > 1:
            await ctx.tg.send(MANY_HINT, **where)
            return True
        if not owned:
            await ctx.tg.send(await gone_toast(ctx, row), **where)
            return True
        if undo:
            await undo_capture(ctx, row)
            await ctx.metrics.note("capture", "wrong")
            await edit_receipt(ctx, row["bot_msg_id"], UNDONE, chat_id=msg.chat_id)
            await ctx.tg.send("↩️ откатил", **where)
            return True
        item = owned[0]
        assert item.id is not None
        if moved is not None and not chat_actions.moves(item, *moved):  # nothing would change: say so
            await ctx.tg.send(f"Уже {chat_actions.where(*moved)}: ничего не менял.", **where)
            return True
        if level is not None and item.type == ItemType.NOTE:  # a note is no deed: it has no level
            await ctx.tg.send(NOTE_NO_LEVEL, **where)
            return True
        if level is not None:
            await set_level(ctx, item, level)
            await ctx.tg.send(LEVEL_SAID[level], **where)
        elif when is not None and (said := _already(ctx, item, *when)) is not None:
            await ctx.tg.send(f"Уже {said}: ничего не менял.", **where)
            return True
        elif subject is not None and item.subject == subject and item.topic == subjects.STUDY_ROLE:
            await ctx.tg.send(f"Уже по предмету {escape(subject)}: ничего не менял.", **where)
            return True
        elif subject is not None:
            if item.topic != subjects.STUDY_ROLE:
                await chat_actions.move(ctx, item.id, subjects.STUDY_ROLE, False)
            await ctx.actions.update(item.id, subject=subject)
            await ctx.tg.send(f"📚 предмет: {escape(subject)}", **where)
        elif moved is not None:
            await chat_actions.move(ctx, item.id, *moved)
        elif when is not None and (day := when[0]) is not None and (ti := when[1]) is not None:
            await _set_when(ctx, item.id, day, ti)
        else:
            await reply_to_card(ctx, item.id, msg)
        await ctx.metrics.note("capture", "reply")
        changed = await ctx.items.get(item.id)
        kept = [k for k in [await ctx.items.get(int(i)) for i in json.loads(row["kept_ids"] or "[]")] if k]
        if changed is not None:  # the receipt shows the new date: the only answer, as on a card
            shorts = await subjects.shorts(ctx)
            await edit_receipt(ctx, row["bot_msg_id"], receipt_text(ctx, [changed], kept, shorts=shorts),
                               kb=await recorded_kb(ctx, row["id"], [changed]), chat_id=msg.chat_id)
    return True
