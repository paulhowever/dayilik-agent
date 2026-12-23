"""One message that reports a deed done and adds another («я сделал <plan line> и добавь …»): the done one gets
«Закрыть?», the new one is recorded, and the receipt never offers to move the deed just done, even when all the words
of the new title sit in the old one."""

from datetime import datetime

import pytest

from planner.models import Item, ItemStatus, ItemType
from tests import test_capture
from planner.services import chat_actions
from planner.text.study import when as study_when
from tests.test_asks_phase3 import MSK, yes_no
from tests.test_capture import CHAT, says, send

env = test_capture.env

DONE_TITLE = "пр вычгем (+ сдать дз вычгем)"
NEW = {"сдать дз вычгем": {"type": "deadline", "title": "сдать дз вычгем", "date": "2026-11-24"}}
ASK = (f"я сделал • {DONE_TITLE} · вт, 20 окт\n\n"
       "и добавь таску: сдать дз вычгем до 24.11")


async def _done_one(env):
    return await env.ctx.items.insert(Item(type=ItemType.EVENT, title=DONE_TITLE, status=ItemStatus.ACTIVE,
                                           topic="itmo", start_at=datetime(2026, 10, 20, tzinfo=MSK), all_day=True))


def _same_buttons(sent):
    return [b for row in (sent.kb.inline_keyboard if sent.kb else []) for b in row if b.text.startswith("🔁")]


async def test_a_deed_he_says_is_done_gets_no_move_button(env):
    """The model answers with the news only. The receipt must not offer to move the deed he reports done."""
    await _done_one(env)
    env.llm.rules = dict(NEW)
    env.llm.responses["assistant"] = says(capture="yes", capture_topic="itmo", capture_lines="сдать дз вычгем до 24.11")
    await send(env, ASK, msg_id=701)
    sent = env.tg.sent[-1]
    assert not _same_buttons(sent), [b.text for b in _same_buttons(sent)]


async def test_without_done_words_the_move_button_stays(env):
    """Still: news of the same deed on another day, nothing said done, still offers «🔁»."""
    await _done_one(env)
    env.llm.rules = dict(NEW)
    env.llm.responses["assistant"] = says(capture="yes", capture_topic="itmo", capture_lines="сдать дз вычгем до 24.11")
    await send(env, "добавь таску: сдать дз вычгем до 24.11", msg_id=703)
    assert _same_buttons(env.tg.sent[-1])


async def test_close_and_add_in_one_message_does_both(env):
    """The model gives both: «Закрыть?» for the first, and the second is recorded, not «Второе не записал»."""
    old = await _done_one(env)
    env.llm.rules = dict(NEW)
    env.llm.responses["assistant"] = says("Предлагаю закрыть.", action="done", action_arg="пр вычгем",
                                          capture="yes", capture_topic="itmo",
                                          capture_lines="сдать дз вычгем до 24.11")
    await send(env, ASK.replace("я сделал", "закрой таску"), msg_id=702)
    proposal = next(s for s in env.tg.sent if s.text.startswith("<b>Закрыть?</b>"))
    assert "Второе не записал" not in "\n".join(s.text for s in env.tg.sent)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 702)] == ["сдать дз вычгем"]
    assert "закрыл" in await chat_actions.resolve(env.ctx, yes_no(proposal), True)
    assert (await env.ctx.items.get(old.id)).status == ItemStatus.DONE


async def test_a_line_that_repeats_the_closed_deed_is_not_recorded(env):
    """The model put the closed deed into the news too: no twin of it is recorded, the other line is."""
    await _done_one(env)
    env.llm.rules = dict(NEW)
    env.llm.responses["assistant"] = says("Предлагаю закрыть.", action="done", action_arg="пр вычгем",
                                          capture="yes", capture_topic="itmo",
                                          capture_lines="пр вычгем\nсдать дз вычгем до 24.11")
    await send(env, ASK.replace("я сделал", "закрой таску"), msg_id=704)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 704)] == ["сдать дз вычгем"]


async def _lab(env):
    return await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title="лаба по стате", status=ItemStatus.ACTIVE,
                                           topic="itmo", start_at=datetime(2026, 11, 20, tzinfo=MSK), all_day=True))


async def test_a_new_deed_sharing_words_with_the_closed_one_is_recorded(env):
    """«лаба стат» closed, «отчёт по лабе по стате» is a deed of its own — recorded, not taken for a twin."""
    await _lab(env)
    env.llm.rules = {"отчёт по лабе по стате": {"type": "deadline", "title": "отчёт по лабе по стате",
                                                "date": "2026-11-24"}}
    env.llm.responses["assistant"] = says("Предлагаю закрыть.", action="done", action_arg="лаба стат",
                                          capture="yes", capture_topic="itmo",
                                          capture_lines="отчёт по лабе по стате до 24.11")
    await send(env, "сдал лабу по стате, добавь отчёт по лабе по стате до 24.11", msg_id=705)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 705)] == ["отчёт по лабе по стате"]


async def test_a_short_action_word_does_not_swallow_the_new_deed(env):
    """The model names the closed deed by one word («вычгем»); the new deed with it is still recorded."""
    await _done_one(env)
    env.llm.rules = dict(NEW)
    env.llm.responses["assistant"] = says("Предлагаю закрыть.", action="done", action_arg="вычгем",
                                          capture="yes", capture_topic="itmo",
                                          capture_lines="сдать дз вычгем до 24.11")
    await send(env, "закрой пр вычгем и добавь сдать дз вычгем до 24.11", msg_id=706)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 706)] == ["сдать дз вычгем"]


async def test_a_line_taken_for_the_closed_deed_is_said_not_lost(env):
    """A line dropped as the deed's twin is named under the proposal, never dropped without a word."""
    await _done_one(env)
    env.llm.responses["assistant"] = says("Предлагаю закрыть.", action="done", action_arg="пр вычгем",
                                          capture="yes", capture_topic="itmo", capture_lines="пр вычгем")
    await send(env, "закрой пр вычгем", msg_id=707)
    assert "Второе не записал: «пр вычгем»" in env.tg.sent[-1].text
    assert await env.ctx.items.by_source(CHAT, 707) == []


async def test_another_deed_done_keeps_the_klk_button(env):
    """«сдал дз по вч гему, коллок через 2 недели» reports another deed done; «🔁 это клк …» stays."""
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="клк по вч гему", status=ItemStatus.ACTIVE,
                                    topic="itmo", start_at=datetime(2026, 10, 20, tzinfo=MSK), all_day=True))
    env.llm.rules = {"коллок": {"type": "deadline", "title": "коллок", "date": "2026-10-30"}}
    env.llm.responses["assistant"] = says(capture="yes", capture_topic="itmo", capture_lines="коллок через 2 недели")
    await send(env, "сдал дз по вч гему, коллок через 2 недели", msg_id=708)
    assert _same_buttons(env.tg.sent[-1])


async def test_a_drop_that_is_a_date_off_still_records_the_news(env):
    """«убери дату у лабы по стате» the model named a drop: the date-off proposal, and the other deed is recorded."""
    await _lab(env)
    env.llm.responses["assistant"] = says("Предлагаю убрать.", action="drop", action_arg="лаба стат",
                                          capture="yes", capture_topic="summary", capture_lines="купить молоко завтра")
    await send(env, "убери дату у лабы по стате, и надо купить молоко завтра", msg_id=709)
    assert any("без даты" in s.text.lower() or "Перенести?" in s.text for s in env.tg.sent), env.tg.sent
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 709)] == ["купить молоко завтра"]


@pytest.mark.parametrize("arg", ["пр вычгем", "вычгем"])
async def test_the_quoted_plan_line_of_the_closed_deed_is_no_new_deed(env, arg):
    """«закрой • <строка плана> · вт, 10 нояб ⏎⏎ и добавь …», the model puts the quoted line into the
    news too. The line is the deed as the plan draws it: said under the proposal, not a new item."""
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title=DONE_TITLE, status=ItemStatus.ACTIVE, topic="itmo",
                                    start_at=datetime(2026, 11, 10, tzinfo=MSK), all_day=True,
                                    source_chat_id=CHAT, source_msg_id=600))
    env.llm.rules = {"пр вычгем (": {"type": "event", "title": DONE_TITLE, "date": "2026-11-10"}, **NEW}
    env.llm.responses["assistant"] = says("Предлагаю закрыть.", action="done", action_arg=arg,
                                          capture="yes", capture_topic="itmo",
                                          capture_lines=f"• {DONE_TITLE} · вт, 10 нояб\nсдать дз вычгем до 24.11")
    await send(env, f"закрой • {DONE_TITLE} · вт, 10 нояб\n\nи добавь сдать дз вычгем до 24.11", msg_id=710)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 710)] == ["сдать дз вычгем"]
    assert "Второе не записал: «• пр вычгем" in "\n".join(s.text for s in env.tg.sent)


@pytest.mark.parametrize("old,new", [("лаба 1 марковские цепи", "лаба 2 марковские цепи"),
                                     ("лаба 1 марковские цепи", "лаба 3 марковские цепи"),
                                     ("кр 1 декартово произведение", "кр 2 декартово произведение"),
                                     ("кр 1 октава", "кр 2 октава")])
async def test_a_number_before_a_month_like_word_is_no_date(env, old, new):
    """«3 марковские», «2 декартово», «2 октава» are words of a deed, not «3 мар»: the new deed is recorded."""
    await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title=old, status=ItemStatus.ACTIVE, topic="itmo",
                                    start_at=datetime(2026, 11, 20, tzinfo=MSK), all_day=True))
    env.llm.rules = {new: {"type": "deadline", "title": new, "date": "2026-11-24"}}
    env.llm.responses["assistant"] = says("Предлагаю закрыть.", action="done", action_arg=old,
                                          capture="yes", capture_topic="itmo", capture_lines=f"{new} до 24.11")
    await send(env, f"закрой {old} и добавь {new} до 24.11", msg_id=711)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 711)] == [new]


@pytest.mark.parametrize("kind", [ItemType.EVENT, ItemType.DEADLINE])
async def test_the_quoted_line_of_a_deed_a_month_overdue_is_no_new_deed(env, kind):
    """He closes an overdue deed by quoting its plan line («· вт, 15 сент», a month ago). The parse rolls
    the past day a year on, so dedupe finds nothing that day; the line is the item as the plan draws it. The item
    has no source message (my.itmo, homework, calendar)."""
    old = await env.ctx.items.insert(Item(type=kind, title=DONE_TITLE, status=ItemStatus.ACTIVE, topic="itmo",
                                          start_at=datetime(2026, 9, 15, tzinfo=MSK), all_day=True))
    quote = f"• {DONE_TITLE} · {study_when(env.ctx.clock, old)}"
    env.llm.rules = {"пр вычгем (": {"type": kind.value, "title": DONE_TITLE, "date": "2026-09-15"}, **NEW}
    env.llm.responses["assistant"] = says("Предлагаю закрыть.", action="done", action_arg="вычгем",
                                          capture="yes", capture_topic="itmo",
                                          capture_lines=f"{quote}\nсдать дз вычгем до 24.11")
    await send(env, f"закрой {quote}\n\nи добавь сдать дз вычгем до 24.11", msg_id=712)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 712)] == ["сдать дз вычгем"]
    assert "Второе не записал: «• пр вычгем" in "\n".join(s.text for s in env.tg.sent)
