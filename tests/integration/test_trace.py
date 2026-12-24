"""The way of one message, kept in memory (services/trace) and told by /why: through the production dispatcher."""

from __future__ import annotations

import re
from datetime import date, timedelta
from html import unescape
from types import SimpleNamespace

import pytest

from planner import guards
from planner.bot.handlers_messages import UNKNOWN_COMMAND
from planner.db import Database
from planner.llm.base import Call
from planner.models import Item, ItemStatus, ItemType
from planner.repo.journal import JournalEntry, JournalRepo
from planner.services import assistant, trace, trace_why
from tests.fakes import ScriptedLLM
from tests.integration.harness import OWNER, Live, Script, buttons, news, plain, private, says
from tests.integration.test_multi_user import UID, mate, press_in, with_access


def report(live) -> Item:
    return Item(type=ItemType.DEADLINE, title="отчёт по практике", topic="summary", status=ItemStatus.ACTIVE,
                start_at=live.clock.now().replace(day=21, hour=0, minute=0), all_day=True)


async def why(live: Live, **kw) -> str:
    """What /why answers, as he reads it."""
    mark = live.api.mark()
    await live.say("/why", **kw)
    (answer,) = live.api.texts(since=mark)
    return plain(answer)


async def recorded_change(live: Live) -> trace.Trace:
    live.gpt.on("assistant", news("купить хлеб"))
    await live.say("купить хлеб")
    return trace.kept(live.ctx)[-1]


async def test_a_recorded_change(make_live):
    live = await make_live()
    t = await recorded_change(live)
    assert t.said == "купить хлеб"
    assert [c.task for c in t.calls] == ["assistant", "parse"]
    assert t.calls[0].answer["capture"] == "yes" and t.calls[0].provider and t.calls[0].ms >= 0
    assert [(r.action, r.after["title"]) for r in t.rows] == [("create", "купить хлеб")]
    assert any("купить хлеб" in s.text for s in t.sent) and not t.fired and not t.pressed
    text = await why(live)
    assert "купить хлеб" in text and "записать в план" in text and "Записал" in text
    assert len(trace.kept(live.ctx)) == 1  # /why itself leaves no trace


async def test_a_question_with_a_button_and_the_yes_that_continues_it(make_live):
    live = await make_live()
    await live.ctx.items.insert(report(live))
    live.gpt.on("assistant", says(action="move", action_arg="на пн: отчёт"))
    await live.say("отчёт перенесли на понедельник")
    t = trace.kept(live.ctx)[-1]
    assert any(label == "✅ Да" for s in t.sent for label, _ in s.buttons) and not t.rows
    assert "кнопк" in await why(live)
    await live.press_label("✅ Да")
    assert len(trace.kept(live.ctx)) == 1 and t.pressed == ["✅ Да"]
    assert [r.action for r in t.rows] == ["move"] and t.executed == ["move"]
    text = await why(live)
    assert "перенести" in text and "✅ Да" in text and "отчёт по практике" in text
    assert "21.10" in text and "19.10" in text  # the journal row: the day before and after


async def test_an_undone_record_is_not_told_as_a_second_one(make_live):
    live = await make_live()
    t = await recorded_change(live)
    await live.press_label("✖ Не то")
    assert t.pressed == ["✖ Не то"] and len(t.rows) == 2
    text = await why(live)
    assert text.count("Записал: «купить хлеб»") == 1 and "«купить хлеб»" in text.split("Ты нажал")[1]
    assert "убрал из плана" in text


def test_a_row_of_an_undo_is_not_told_as_a_new_item(clock):
    row = JournalEntry(2, "", "g", "undo", 1, None, {"title": "купить хлеб", "start_at": None}, "user", False)
    text = plain(trace_why.told(trace.Trace(clock.now(), 1, 1, "x", rows=[row])))
    assert "Отменил" in text and "Записал" not in text


def test_a_day_of_another_year_is_told_with_its_year(clock):
    wrong, right = date(2025, 10, 15), date(2026, 10, 15)
    item = {"type": "deadline", "title": "отчёт", "date": wrong.isoformat()}
    t = trace.Trace(clock.now(), 1, 1, "x", calls=[Call("parse", "p", {}, None, 0, {"items": [item]})],
                    fired=[("last_year", (wrong, clock.now()), right)])
    text = plain(trace_why.told(t))
    assert "срок, 15.10.2025" in text and "15.10.2025 → 15.10." in text
    t.fired = [("writing_day", (wrong, "отчёт", clock.now()), None)]
    assert "которого в строке нет: 15.10.2025." in plain(trace_why.told(t))


async def test_what_is_written_and_asked_for_someone_else_is_not_in_the_trace(make_live, tmp_path):
    """His message may make the code write into another person's base: its row ids are that base's."""
    live = await make_live()
    ctx = live.ctx
    await ctx.journal.add("earlier", "create", 1, None, {"title": "давнее"})
    other = Database(str(tmp_path / "other.db"))
    await other.connect()
    theirs = ScriptedLLM(other, ctx.clock)
    Script(theirs).on("assistant", says("чужое"))
    t = trace.started(ctx, ctx.chat_id, 1, "x")
    async with trace.following(ctx, t):
        await JournalRepo(other, ctx.clock).add("g", "create", 1, None, {"title": "чужое"})
        await theirs.complete("assistant", {"required": []}, "text", system="s", content="c")
        await ctx.journal.add("g2", "create", 2, None, {"title": "своё"})
    await other.close()
    assert [r.after["title"] for r in t.rows] == ["своё"] and not t.calls


async def test_a_reply_with_no_change(make_live):
    live = await make_live()
    live.gpt.on("assistant", says("На этой неделе свободно."))
    await live.say("что на неделе?")
    t = trace.kept(live.ctx)[-1]
    assert not t.rows and not t.fired and t.sent[-1].text == "На этой неделе свободно."
    text = await why(live)
    assert "На этой неделе свободно." in text and "План не менял" in text


async def test_a_refusing_guard_keeps_what_it_refused(make_live):
    live = await make_live()
    live.gpt.on("assistant", says("Перенёс отчёт на пятницу."))
    await live.say("перенеси отчёт на пятницу")
    t = trace.kept(live.ctx)[-1]
    assert [(name, args[0]) for name, args, _ in t.fired] == [("claims_deed", "Перенёс отчёт на пятницу.")]
    text = await why(live)
    assert "Код поправил" in text and "Перенёс отчёт на пятницу." in text
    assert plain(assistant.NOT_DONE_BOARD)[:30] in text


async def test_a_correcting_guard_keeps_before_and_after(make_live):
    live = await make_live()
    live.gpt.on("assistant", says(capture="maybe", capture_topic="summary", capture_lines="полить цветы сегодня"))
    await live.say("сегодня полить цветы")
    t = trace.kept(live.ctx)[-1]
    assert [(args[0], result) for name, args, result in t.fired if name == "hedged_deed"] == [("maybe", "yes")]


def test_every_guard_has_its_phrase():
    """A new guard comes with the words /why tells it in."""
    assert set(trace_why.GUARDS) == set(guards.REGISTRY)


async def test_a_reply_that_passes_over_the_change_is_told(make_live):
    live = await make_live()
    await live.ctx.items.insert(report(live))
    live.gpt.on("assistant", says("Отчёт по практике стоит на пятницу."))
    await live.say("перенеси отчёт по практике на пятницу")
    text = await why(live)
    assert "модель ответила «Отчёт по практике стоит на пятницу.»" in text
    assert "ответ не убрал, а дописал под ним, что план не менял" in text
    assert "а план остался как был" in text and "План не менял." in text


async def test_a_line_the_parse_skipped_is_told(make_live):
    live = await make_live()
    live.gpt.llm.rules["сварить варенье"] = None  # the parser finds no deed in it
    live.gpt.on("assistant", news("купить гуашь\nсварить варенье"))
    await live.say("купить гуашь и сварить варенье")
    text = await why(live)
    assert "не увидела дела в строке «сварить варенье»: она не записана" in text
    assert "Записал: «купить гуашь»" in text


async def test_two_guards_on_one_message_are_told_in_order_and_once(make_live):
    live = await make_live()
    live.gpt.llm.rules["сварить варенье"] = None
    live.gpt.on("assistant", says(capture="maybe", capture_topic="summary",
                                  capture_lines="завтра купить гуашь\nсварить варенье"))
    await live.say("завтра купить гуашь и сварить варенье")
    assert [name for name, *_ in trace.kept(live.ctx)[-1].fired] == ["hedged_deed", "skipped_line"]
    said = [line for line in (await why(live)).splitlines() if line.startswith("Код поправил:")]
    assert len(said) == 2 and "не стал переспрашивать" in said[0] and "«сварить варенье»" in said[1]


def visible(html: str) -> int:
    """What Telegram counts: UTF-16 units of the text after the markup."""
    return len(unescape(re.sub(r"<[^>]+>", "", html)).encode("utf-16-le")) // 2


@pytest.mark.parametrize("count", [40, 200])  # 200: the model's reading alone is longer than a message
def test_a_long_why_fits_one_message(clock, count):
    lines = [f"сдать <черновик> & правки по разделу {n} методички, с приложением 📎" for n in range(count)]
    items = [{"type": "task", "title": line} for line in lines]
    rows = [JournalEntry(n, "", "g", "create", n, None, {"title": line, "start_at": None}, "user", False)
            for n, line in enumerate(lines)]
    t = trace.Trace(clock.now(), 1, 1, "\n".join(lines), rows=rows,
                    calls=[Call("parse", "p", {}, None, 0, {"items": items})])
    html = trace_why.told(t)
    assert visible(html) <= 4096
    assert html.startswith("<b>Как я это обработал</b> · ")
    assert re.search(r"\n…дальше не поместилось строк: \d+\.\Z", html)
    assert not re.search(r"[<>&]", re.sub(r"</?b>|&(?:amp|lt|gt);", "", html))  # no half of a tag or an entity


def test_what_is_left_out_of_why_is_counted(clock):
    rows = [JournalEntry(n, "", "g", "create", n, None, {"title": f"дело номер {n} " + "и ещё" * 20, "start_at": None},
                         "user", False) for n in range(100)]
    html = trace_why.told(trace.Trace(clock.now(), 1, 1, "x", rows=rows))
    whole = sum(1 for line in html.split("\n") if line.startswith("Записал: ") and line.endswith("."))
    assert visible(html) <= 4096 and whole + int(re.search(r"строк: (\d+)", html)[1]) == 100


def test_the_same_correction_is_told_once(clock):
    """Two items of one message with the same wrong day: one line says it."""
    fired = ("last_year", (date(2025, 10, 15), clock.now()), date(2026, 10, 15))
    text = plain(trace_why.told(trace.Trace(clock.now(), 1, 1, "x", fired=[fired, fired])))
    assert text.count("дата была в прошлом") == 1


async def test_why_as_a_reply_tells_of_that_message(make_live):
    live = await make_live()
    assert await why(live) == trace_why.NOTHING_YET
    await recorded_change(live)
    receipt = live.last_send()
    live.gpt.on("assistant", says("Свободно."))
    await live.say("что завтра?")
    assert "что завтра?" in await why(live)
    assert "купить хлеб" in await why(live, reply_to=receipt)
    assert await why(live, reply_to=4) == trace_why.NOT_KEPT


def held(ctx) -> list[str]:
    """What the context holds in memory, read past the age check of `kept`."""
    return [t.said for t in ctx.extras.get(trace._TRACES, ())]


async def test_a_trace_is_told_for_a_day_and_then_gone(make_live):
    live = await make_live()
    old = await recorded_change(live)
    live.clock.set(old.at + timedelta(hours=23, minutes=59))
    assert "купить хлеб" in await why(live)
    live.clock.set(old.at + timedelta(hours=24))
    assert await why(live) == trace_why.NOTHING_YET
    assert held(live.ctx) == []  # gone, not only hidden


async def test_an_old_trace_goes_when_a_new_one_is_kept(make_live):
    live = await make_live()
    old = await recorded_change(live)
    live.clock.set(old.at + timedelta(hours=25))
    live.gpt.on("assistant", says("Ок."))
    await live.say("раз")
    assert held(live.ctx) == ["раз"]


async def test_a_press_a_day_later_does_not_bring_a_trace_back(make_live):
    live = await make_live()
    old = await recorded_change(live)
    live.clock.set(old.at + timedelta(hours=25))
    await live.press_label("✖ Не то")
    assert held(live.ctx) == []


async def test_only_the_last_are_kept(make_live, monkeypatch):
    monkeypatch.setattr(trace, "KEPT", 2)
    live = await make_live()
    live.gpt.on("assistant", says("Ок."))
    for said in ("раз", "два", "три"):
        await live.say(said)
    assert [t.said for t in trace.kept(live.ctx)] == ["два", "три"]


@pytest.mark.parametrize("broken", ["_new", "note_sent", "_collect"])
async def test_tracing_that_raises_never_touches_the_message(make_live, monkeypatch, caplog, broken):
    def boom(*a, **kw):
        raise RuntimeError("an error that quotes him")

    monkeypatch.setattr(trace, broken, boom)
    live = await make_live()
    live.gpt.on("assistant", news("купить хлеб"))
    await live.say("купить хлеб")
    assert [i.title for i in await live.ctx.items.query()] == ["купить хлеб"]
    receipts = [plain(t) for t in live.api.texts()]
    assert len(receipts) == 1 and "купить хлеб" in receipts[0]
    assert "an error that quotes him" not in caplog.text  # nothing of his goes to the logs


async def test_a_guest_s_message_is_kept_for_nobody(make_live, tmp_path):
    """/why is the owner's: a guest has no way to read a trace, so none is kept."""
    live = await with_access(await make_live(), tmp_path)
    live.gpt.on("assistant", says("Свободно."))
    await live.say("что у меня?")
    await mate(live, "/start")
    await press_in(live, OWNER, f"acc:ok:{UID}")
    await press_in(live, UID, "acc:yes")
    (gpt,) = live.guest_gpt
    gpt.on("assistant", says("у тебя пока пусто"))
    await mate(live, "секрет гостя")
    assert [t.said for t in trace.kept(live.ctx)] == ["что у меня?"]
    assert held(live.ctx.tenants.get(UID)) == []
    text = await why(live)
    assert "что у меня?" in text and "секрет гостя" not in text
    mark = live.api.mark()
    await mate(live, "/why")  # a guest has no such command
    assert live.api.texts(chat=UID, since=mark) == [UNKNOWN_COMMAND]


def test_only_his_own_message_in_his_own_chats_is_traced():
    owner = SimpleNamespace(id=OWNER, in_planner=lambda chat_id: chat_id == -1)
    ctx = SimpleNamespace(owner=owner)
    mine = private(OWNER)
    assert trace.is_his(ctx, OWNER, mine) and trace.is_his(ctx, OWNER, SimpleNamespace(id=-1, type="supergroup"))
    group = SimpleNamespace(id=-2, type="supergroup")  # the groupmates' chat, served by the owner's context
    assert not trace.is_his(ctx, UID, group) and not trace.is_his(ctx, OWNER, group)
    assert not trace.is_his(ctx, UID, SimpleNamespace(id=-1, type="supergroup"))


async def test_why_adds_no_buttons(make_live):
    live = await make_live()
    await recorded_change(live)
    mark = live.api.mark()
    await live.say("/why")
    assert buttons(live.api.sends(since=mark)[0]) == []
