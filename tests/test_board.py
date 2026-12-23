"""The live plan messages: one bot message in summary and one in itmo, edited in place."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from aiogram.methods import SendMessage, SendPhoto
from aiogram.types import BufferedInputFile, Chat, Message, Update, User

from planner.bot.quiet import QuietTopics
from planner.features.board import BoardFeature, service
from planner.features import load_features
from planner.models import Item, ItemStatus, ItemType
from planner.services.pinned import sync_pinned
from planner.topics import plan_post
from tests.fakes import BOT_THREAD, CHAT, OWNER, live_env, make_env, test_bot

MSK = ZoneInfo("Europe/Moscow")
LMS = "https://lms.example.org/lesson/12345/"
DOC = "https://docs.google.com/document/d/x/edit"
ZOOM = "https://zoom.us/j/1"
SRC = '<a href="https://t.me/c/1234567890/5">'  # his own message the line came from (item(): msg 5)
BOT = User(id=777, is_bot=True, first_name="planner")  # not the owner (tests/fakes: OWNER = 1)


def at(day: int, hour: int = 0, minute: int = 0, month: int = 10) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=MSK)


def item(title, *, type=ItemType.TASK, topic="work", start=None, all_day=None, status=ItemStatus.ACTIVE,
         subject=None, meta=None, msg_id=5) -> Item:
    return Item(type=type, title=title, topic=topic, status=status, subject=subject, start_at=start,
                all_day=(start is not None and start.hour == 0) if all_day is None else all_day,
                source_chat_id=CHAT if msg_id else None, source_msg_id=msg_id, meta=meta or {})


STUDY = [
    item("истмуз: ЛР4 Разбор фуги", type=ItemType.DEADLINE,
         topic="itmo", subject="истмуз", start=at(4, 18, month=11), msg_id=None,
         meta={"source": "hw:lms:истмуз:12345", "url": LMS}),
    item("ос дз контейнеры", type=ItemType.DEADLINE, topic="itmo", subject="ос", start=at(18, month=11)),
    item("защита лабы", type=ItemType.EVENT, topic="itmo", subject="истмуз", start=at(20, 14)),
    item("музей: каталог", topic="itmo", subject="музей", msg_id=None,
         meta={"source": "hw:doc:музей:catalog", "url": DOC}),
    item("Матанализ (лекция)", type=ItemType.EVENT, topic="itmo", start=at(19, 10), msg_id=None,
         meta={"schedule_key": "myitmo", "link": ZOOM}),
    item("англ", type=ItemType.EVENT, topic="itmo", start=at(19, 12), meta={"rrule": "FREQ=WEEKLY;BYDAY=MO"}),
    item("сдал лабу 3", topic="itmo", status=ItemStatus.DONE),
]
PLAN = [
    item("занести справку", start=at(14)),  # overdue: still to do
    item("кино", type=ItemType.EVENT, topic="fam", start=at(15, 18)),  # a past event: gone
    item("купить воду", start=at(16)),
    item("созвон", type=ItemType.EVENT, start=at(16, 15)),
    item("оплатить интернет", type=ItemType.DEADLINE, start=at(17)),
    item("зал", type=ItemType.EVENT, topic="gym", start=at(19, 18)),
    item("поход", type=ItemType.EVENT, topic="fam", start=at(30)),
    item("обновить анкету"),
    item("идея: бот", type=ItemType.NOTE, topic="me"),
    item("Арсенал — Спартак", type=ItemType.EVENT, topic="sport", start=at(18, 19)),
    item("пробежка", type=ItemType.EVENT, topic="gym", start=at(16, 8), meta={"rrule": "FREQ=WEEKLY;BYDAY=MO,WE"}),
    item("карточка", status=ItemStatus.PROPOSED, start=at(16)),
]

ITMO_TEXT = (
    "🎓 <b>Учёба</b>\n"
    "\n<b>События</b>\n"
    "• истмуз: защита лабы · вт, 20 окт, 14:00\n"
    "\n<b>Дедлайны</b>\n"
    f'• <a href="{LMS}">истмуз: ЛР4 Разбор фуги</a> · до ср, 4 нояб\n'
    "• ос дз контейнеры · до ср, 18 нояб\n"
    "\n<b>Без даты</b>\n"
    f'• <a href="{DOC}">музей: каталог</a>'
)


def mine(title: str) -> str:
    return f"{SRC}{title}</a>"


SUMMARY_TEXT = (
    "🗂 <b>План</b>\n"
    "\n<b>ПТ · 16 окт</b> · сегодня\n"
    f"• ⚠️ ср, 14 окт · {mine('занести справку')}\n"
    f"• {mine('купить воду')}\n"
    f"• 15:00 {mine('созвон')}\n"
    "\n<b>СБ · 17 окт</b>\n"
    f"• ⏳ {mine('оплатить интернет')}\n"
    "\n<b>ВС · 18 окт</b>\n"
    "• ⚽ 1 матч\n"
    "\n<b>ПН · 19 окт</b>\n"
    f"• 08:00 {mine('пробежка')}\n"
    f'• 10:00 <a href="{ZOOM}">Матанализ (лекция)</a>\n'
    f"• 12:00 {mine('англ')}\n"
    f"• 18:00 {mine('зал')}\n"
    "\n<b>ВТ · 20 окт</b>\n"
    f"• 14:00 {mine('истмуз: защита лабы')}\n"
    "\n<b>СР · 21 окт</b>\n"
    f"• 08:00 {mine('пробежка')}\n"
    "\n<b>ЧТ · 22 окт</b>\n—\n"
    "\n<b>ПТ · 23 окт</b>\n—\n"
    "\n<b>СБ · 24 окт</b>\n—\n"
    "\n<b>ВС · 25 окт</b>\n—\n"
    "\n<b>ПН · 26 окт</b>\n"
    f"• 08:00 {mine('пробежка')}\n"
    f"• 12:00 {mine('англ')}\n"
    "\n<b>ВТ · 27 окт</b>\n—\n"
    "\n<b>СР · 28 окт</b>\n"
    f"• 08:00 {mine('пробежка')}\n"
    "\n<b>ЧТ · 29 окт</b>\n—\n"
    "\n<b>Позже</b>\n"
    f"• пт, 30 окт · {mine('поход')}\n"
    f'• ср, 4 нояб, 18:00 · ⏳ <a href="{LMS}">истмуз: ЛР4 Разбор фуги</a>\n'
    f"• ср, 18 нояб · ⏳ {mine('ос дз контейнеры')}\n"
    "\n<b>Без даты</b>\n"
    f'• <a href="{DOC}">музей: каталог</a>\n'
    f"• {mine('обновить анкету')}"
)

DAY_NAMES = ["ПТ · 16 окт", "СБ · 17 окт", "ВС · 18 окт", "ПН · 19 окт", "ВТ · 20 окт", "СР · 21 окт", "ЧТ · 22 окт",
             "ПТ · 23 окт", "СБ · 24 окт", "ВС · 25 окт", "ПН · 26 окт", "ВТ · 27 окт", "СР · 28 окт", "ЧТ · 29 окт"]
EMPTY_DAYS = "".join(f"\n<b>{d}</b>{' · сегодня' if n == 0 else ''}\n—\n" for n, d in enumerate(DAY_NAMES))


@pytest.fixture
async def env(db, clock):
    board = BoardFeature(delay=None)
    e = await make_env(db, clock, features=[board])
    e.board = board
    return e


async def put(env, items):
    for i in items:
        await env.ctx.items.insert(i)


def in_thread(env, thread):
    return [s for s in env.tg.sent if s.thread_id == thread]


async def test_two_messages_one_per_topic(env):
    await put(env, STUDY + PLAN)
    await env.board.refresh_job(env.ctx)
    (itmo,) = in_thread(env, 20)
    (summary,) = in_thread(env, 10)
    assert itmo.text == ITMO_TEXT
    assert summary.text == SUMMARY_TEXT
    assert len(env.tg.sent) == 2 and env.tg.cards() == []
    assert await env.ctx.kv.get(service.STATE) == {
        "itmo": {"id": itmo.msg_id, "thread": 20, "hash": service.digest(itmo.text)},
        "summary": {"id": summary.msg_id, "thread": 10, "hash": service.digest(summary.text)},
    }


async def test_the_itmo_message_shows_one_line_of_one_deed(env):
    await put(env, [item("матан", topic="itmo", subject="матан", start=at(20, month=11), msg_id=5),
                    item("кр по матану", type=ItemType.EVENT, topic="itmo", subject="Математический анализ",
                         start=at(20, month=11), msg_id=6)])
    await env.board.refresh_job(env.ctx)
    (itmo,) = in_thread(env, 20)
    assert itmo.text == "🎓 <b>Учёба</b>\n\n<b>События</b>\n• Математический анализ: кр по матану · пт, 20 нояб"


async def test_an_empty_plan_still_has_its_two_messages(env):
    await env.board.refresh_job(env.ctx)
    (itmo,) = in_thread(env, 20)
    (summary,) = in_thread(env, 10)
    assert itmo.text == "🎓 <b>Учёба</b>\nоткрытого нет"
    assert summary.text == "🗂 <b>План</b>\n" + EMPTY_DAYS.rstrip("\n")


async def test_an_item_change_edits_after_the_debounce_and_the_same_text_is_not_edited(env):
    await put(env, PLAN)
    await env.board.refresh_job(env.ctx)
    await env.board.refresh_job(env.ctx)
    assert [s.edits for s in env.tg.sent] == [0, 0]  # nothing changed: no edit
    async with env.ctx.actions.group("create", actor="user") as g:
        await g.save(None, item("позвонить в банк", start=at(16, 11)))
    assert [s.edits for s in env.tg.sent] == [0, 0]  # the event only marks it: the refresh comes later
    await env.board.flush(env.ctx)
    itmo, summary = env.tg.sent
    assert (itmo.edits, summary.edits) == (0, 1) and f"• 11:00 {mine('позвонить в банк')}" in summary.text


async def test_many_changes_make_one_refresh(db, clock, monkeypatch):
    """Five changes inside the debounce are one refresh. The debounce waits on a gate the test opens, not on the
    clock: a real 0.05 s was too short on a loaded machine (two refreshes) and slept 0.2 s on every run."""
    gate = asyncio.Event()

    class Held:  # `asyncio` as the board service sees it: its debounce sleep waits for the gate
        def __getattr__(self, name):
            return getattr(asyncio, name)

        @staticmethod
        async def sleep(_delay):
            await gate.wait()

    monkeypatch.setattr(service, "asyncio", Held())
    refreshes: list[bool] = []
    refresh = service.refresh

    async def counted(ctx, *, force=False):
        refreshes.append(force)
        await refresh(ctx, force=force)

    monkeypatch.setattr(service, "refresh", counted)
    board = BoardFeature(delay=0.05)
    e = await make_env(db, clock, features=[board])
    await board.refresh_job(e.ctx)
    refreshes.clear()
    for n in range(5):
        async with e.ctx.actions.group("create", actor="user") as g:
            await g.save(None, item(f"дело {n}"))
    assert [s.edits for s in e.tg.sent] == [0, 0] and refreshes == []  # the debounce holds
    gate.set()
    await board.flush(e.ctx)
    assert refreshes == [False]  # one refresh for the five changes
    assert [s.edits for s in e.tg.sent] == [0, 1]
    await board.on_shutdown(e.ctx)


class Virtual:
    """`asyncio` as the board service sees it, on a time the test moves: no real sleeping."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleepers: list[tuple[float, asyncio.Future]] = []

    def __getattr__(self, name):
        return getattr(asyncio, name)

    def get_running_loop(self):
        return SimpleNamespace(time=lambda: self.now)

    async def sleep(self, delay):
        woken = asyncio.get_running_loop().create_future()
        self.sleepers.append((self.now + delay, woken))
        await woken

    async def until(self, moment: float) -> None:
        """Move the time to `moment`, waking each sleeper at its own second."""
        while True:
            for _ in range(3):
                await asyncio.sleep(0)  # a new task reaches its sleep
            self.sleepers = [s for s in self.sleepers if not s[1].done()]
            due = min((s for s in self.sleepers if s[0] <= moment + 1e-9), key=lambda s: s[0], default=None)
            if due is None:
                break
            self.sleepers.remove(due)
            self.now = max(self.now, due[0])
            due[1].set_result(None)
        self.now = moment


@pytest.mark.parametrize(
    ("changes", "drawn"),
    [
        pytest.param([0], [5], id="five seconds after one change"),
        pytest.param([0, 3, 6], [11], id="counted from the last change"),
        pytest.param([0, 3, 6, 9, 12, 15, 18], [20], id="no later than twenty after the first"),
        pytest.param([0, 30], [5, 35], id="a change after a refresh has its own wait"),
    ],
)
async def test_the_post_is_drawn_soon_after_the_changes(db, clock, monkeypatch, changes, drawn):
    """The debounce is short: a closed item leaves the post soon after the answer."""
    virtual = Virtual()
    monkeypatch.setattr(service, "asyncio", virtual)
    refreshes: list[float] = []

    async def noted(ctx, *, force=False):
        refreshes.append(virtual.now)

    monkeypatch.setattr(service, "refresh", noted)
    board = BoardFeature()
    e = await make_env(db, clock, features=[board])
    for n, moment in enumerate(changes):
        await virtual.until(moment)
        async with e.ctx.actions.group("create", actor="user") as g:
            await g.save(None, item(f"дело {n}"))
    await virtual.until(200)
    assert refreshes == drawn  # the very seconds, nothing earlier and nothing after
    await board.on_shutdown(e.ctx)


class Refused(Exception):
    def __init__(self, retry_after=0):
        self.retry_after = retry_after


@pytest.fixture
def timed(monkeypatch):
    """A Board on virtual time, its refresh noted in run.calls and followed by run.then: (board, virtual, run)."""
    virtual = Virtual()
    monkeypatch.setattr(service, "asyncio", virtual)
    run = SimpleNamespace(calls=[], then=None)

    async def noted(ctx, *, force=False):
        run.calls.append(virtual.now)
        if run.then is not None:
            await run.then()

    monkeypatch.setattr(service, "refresh", noted)
    board = service.Board()
    yield board, virtual, run
    board.cancel()


async def test_changes_during_a_refresh_waiting_out_a_429_make_one_more(timed):
    """Changes made during a pause do not each queue a refresh of their own behind the lock."""
    board, virtual, run = timed

    async def paused_once():
        run.then = None
        await virtual.sleep(60)  # tg.paced waits a short 429 out inside the call

    run.then = paused_once
    for moment in range(0, 64, 8):
        await virtual.until(moment)
        board.touch(None)
    await virtual.until(400)
    assert run.calls == [5, 65] and not board.dirty, run.calls


async def test_a_change_during_a_refused_refresh_does_not_bypass_retry_after(timed):
    board, virtual, run = timed

    async def refused():
        await virtual.sleep(2)
        raise Refused(300)

    run.then = refused
    board.touch(None)
    await virtual.until(6)
    board.touch(None)
    await virtual.until(306)
    assert run.calls == [5]
    run.then = None
    await virtual.until(400)
    assert run.calls == [5, 307]


async def test_a_change_after_the_last_retry_still_waits_out_retry_after(timed):
    board, virtual, run = timed

    async def refused():
        raise Refused(300)

    run.then = refused
    board.touch(None)
    await virtual.until(5 + 300 * service.RETRIES)
    assert run.calls == [5 + 300 * n for n in range(service.RETRIES + 1)]  # the last one: no retry of its own
    run.then = None
    await virtual.until(1600)
    board.touch(None)
    await virtual.until(2000)
    assert run.calls[service.RETRIES + 1:] == [1805]


async def test_a_refused_refresh_is_tried_again_after_retry_seconds_whatever_changes(timed):
    board, virtual, run = timed

    async def refused_once():
        run.then = None
        raise ConnectionError

    run.then = refused_once
    board.touch(None)
    await virtual.until(15)
    board.touch(None)
    await virtual.until(600)
    assert run.calls == [5, 5 + service.RETRY]


async def test_a_change_after_the_retries_are_spent_is_drawn_soon(timed):
    board, virtual, run = timed

    async def refused():
        raise ConnectionError

    run.then = refused
    board.touch(None)
    await virtual.until(3000)
    assert len(run.calls) == service.RETRIES + 1
    run.then = None
    board.touch(None)
    await virtual.until(3100)
    assert run.calls[-1] == 3005 and not board.dirty


async def test_shutdown_cancels_a_pending_refresh(db, clock):
    board = BoardFeature(delay=30)
    e = await make_env(db, clock, features=[board])
    async with e.ctx.actions.group("create", actor="user") as g:
        await g.save(None, item("дело"))
    await board.on_shutdown(e.ctx)
    await asyncio.sleep(0)
    assert e.tg.sent == []


async def test_the_day_job_moves_today_and_tomorrow(env):
    await put(env, PLAN)
    await env.board.refresh_job(env.ctx)
    env.clock.set(at(17, 0, 5))
    await env.board.refresh_job(env.ctx)
    summary = in_thread(env, 10)[0]
    assert (f"<b>СБ · 17 окт</b> · сегодня\n• ⚠️ ср, 14 окт · {mine('занести справку')}\n"
            f"• ⚠️ пт, 16 окт · {mine('купить воду')}\n• ⏳ {mine('оплатить интернет')}") in summary.text
    assert "<b>ВС · 18 окт</b>\n• ⚽ 1 матч" in summary.text and summary.edits == 1
    assert "ПТ · 16 окт" not in summary.text and f"<b>ПТ · 30 окт</b>\n• {mine('поход')}" in summary.text  # 14 days
    (job,) = env.board.jobs()
    assert (job.id, job.schedule) == ("board.daily", "00:05")
    assert job.after_start is not None  # a deploy renders the new text at once


async def test_a_deleted_message_is_sent_again_once(env):
    await env.board.refresh_job(env.ctx)
    _, summary = env.tg.sent
    del env.tg.messages[summary.msg_id]  # the owner deleted it
    await put(env, PLAN[:3])
    await env.board.refresh_job(env.ctx)
    assert len(env.tg.sent) == 3
    new = env.tg.sent[2]
    assert new.thread_id == 10 and (await env.ctx.kv.get(service.STATE))["summary"]["id"] == new.msg_id
    await put(env, PLAN[3:5])
    await env.board.refresh_job(env.ctx)
    assert len(env.tg.sent) == 3 and new.edits == 1


async def test_the_command_finds_a_deleted_message_even_when_nothing_changed(env):
    await env.board.refresh_job(env.ctx)
    del env.tg.messages[env.tg.sent[1].msg_id]
    await env.board.refresh_job(env.ctx)
    assert len(env.tg.sent) == 2  # the same text: not even tried
    replies = []

    async def reply(text, **_):
        replies.append(text)

    handler = env.board.router().message.handlers[0].callback
    await handler(SimpleNamespace(reply=reply), ctx=env.ctx)  # /board
    assert len(env.tg.sent) == 3 and env.tg.sent[2].thread_id == 10
    assert replies == ["🗂 Обновил сообщения плана в summary и itmo"]


async def test_a_long_plan_cuts_the_tail_of_later(env):
    await put(env, [item(f"дело номер {n} с длинным названием, чтобы набрать текст", msg_id=None,
                         start=at(1, month=12) + timedelta(days=n)) for n in range(150)])
    await put(env, PLAN)
    await env.board.refresh_job(env.ctx)
    text = in_thread(env, 10)[0].text
    assert service.visible_len(text) <= service.LIMIT
    later = text.split("<b>Позже</b>\n")[1].split("\n\n")[0].splitlines()
    shown = len(later) - 1
    assert later[0] == f"• пт, 30 окт · {mine('поход')}" and later[-1] == f"…показано {shown} из 151"
    assert shown > 10
    assert f"<b>Без даты</b>\n• {mine('обновить анкету')}" in text  # only the tail of «позже» goes


async def test_the_week_cuts_later_then_undated_then_the_last_days_and_today_last(env):
    long = "с очень длинным названием, чтобы набрать текст на лимит сообщения"
    await put(env, [item(f"сегодня {n} {long}", start=at(16)) for n in range(3)])
    await put(env, [item(f"суббота {n} {long}", start=at(17)) for n in range(40)])
    await put(env, [item(f"понедельник {n} {long}", start=at(19)) for n in range(40)])
    await put(env, [item(f"потом {n} {long}", start=at(1, month=12)) for n in range(20)])
    await put(env, [item(f"через неделю {n} {long}", start=at(29)) for n in range(10)])
    await put(env, [item(f"когда-нибудь {n} {long}") for n in range(5)])
    await env.board.refresh_job(env.ctx)
    text = in_thread(env, 10)[0].text
    assert service.visible_len(text) <= service.LIMIT
    assert "<b>Позже</b>\n…показано 0 из 20" in text and "<b>Без даты</b>\n…показано 0 из 5" in text
    assert "<b>ЧТ · 29 окт</b>\n…показано 0 из 10" in text  # the last day loses its lines first
    monday = text.split("<b>ПН · 19 окт</b>\n")[1].split("\n\n")[0].splitlines()
    assert monday[-1].startswith("…показано ") and len(monday) > 1
    saturday = text.split("<b>СБ · 17 окт</b>\n")[1].split("\n\n")[0].splitlines()
    assert len(saturday) == 40 and "…показано" not in text.split("<b>ПН · 19 окт</b>")[0]  # today and sat whole


async def test_trainings_and_routines_are_lines_of_their_days_and_matches_one_count(env):
    await put(env, [
        item("тренировка", type=ItemType.EVENT, topic="gym", start=at(12, 19), all_day=False, msg_id=None,
             meta={"rrule": "FREQ=WEEKLY;BYDAY=MO,FR"}),
        item("зал", type=ItemType.EVENT, topic="gym", start=at(17), msg_id=None),
        item("зал", type=ItemType.EVENT, topic="gym", start=at(22), status=ItemStatus.DONE),
        item("Арсенал — Спартак", type=ItemType.EVENT, topic="sport", start=at(18, 16), msg_id=None),
        item("ЦСКА — Динамо", type=ItemType.EVENT, topic="sport", start=at(18, 19), msg_id=None),
        item("идея", type=ItemType.NOTE, topic="me", start=at(18)),
        item("видос", topic="yt", start=at(18)),  # a topic the bot ignores
    ])
    await env.board.refresh_job(env.ctx)
    text = in_thread(env, 10)[0].text
    assert "<b>ПТ · 16 окт</b> · сегодня\n• 19:00 тренировка\n" in text
    assert "<b>СБ · 17 окт</b>\n• зал\n" in text
    assert "<b>ВС · 18 окт</b>\n• ⚽ 2 матча\n" in text  # a count, not the matches
    assert "<b>ПН · 19 окт</b>\n• 19:00 тренировка\n" in text
    assert "<b>ЧТ · 22 окт</b>\n—" in text  # a closed one is not on it
    assert "тренировка)" not in text and "идея" not in text and "видос" not in text


async def test_the_post_fits_fourteen_busy_days(env):
    """A busy fortnight of the owner's size (classes, study, his own items) with long
    titles: one message, nothing cut."""
    for n in range(14):
        day = at(16) + timedelta(days=n)
        await put(env, [
            item(f"Математическая статистика (практика) {n}", type=ItemType.EVENT, topic="itmo", msg_id=None,
                 start=day.replace(hour=10), meta={"schedule_key": "myitmo", "link": ZOOM}),
            item(f"Инженерия программных систем (лекция) {n}", type=ItemType.EVENT, topic="itmo", msg_id=None,
                 start=day.replace(hour=13), meta={"schedule_key": "myitmo"}),
            item(f"лаба номер {n} по базам данных", type=ItemType.DEADLINE, topic="itmo", subject="Базы данных",
                 start=day.replace(hour=23)),
            item(f"своё дело {n}", start=day),
        ])
    await env.board.refresh_job(env.ctx)
    text = in_thread(env, 10)[0].text
    assert "показано" not in text and service.visible_len(text) < service.LIMIT


# the branches SUMMARY_TEXT does not reach: a trip under way, overdue work with a time, an event of several days
# ahead, matches on a day with lines
BRANCHES = [
    item("поездка", type=ItemType.EVENT, topic="fam", start=at(14), meta={}),
    item("отчёт <1> & co", type=ItemType.DEADLINE, start=at(15, 18, 30)),
    item("конфа", type=ItemType.EVENT, start=at(22)),
    item("ЦСКА — Динамо", type=ItemType.EVENT, topic="sport", start=at(16, 19), msg_id=None),
]
BRANCHES[0].end_at, BRANCHES[2].end_at = at(18), at(24)


async def _owner_only(ctx, day):
    return ["• чужая строка"]  # day_sections are a personal chat's, never the owner's summary


@pytest.mark.parametrize(("many", "shown"), [(0, "7852dc2751fc8d83"), (150, "372e7151a33b0166")])
async def test_the_summary_post_is_byte_for_byte_the_same(env, many, shown):
    env.ctx.day_sections.append(_owner_only)
    await put(env, [*PLAN, *STUDY, *BRANCHES])
    await put(env, [item(f"дело номер {n} с длинным названием, чтобы набрать текст на лимит", msg_id=None,
                         start=at(17) + timedelta(days=n % 30)) for n in range(many)])
    text = await service.summary_text(env.ctx, await service.naming(env.ctx))
    assert service.digest(text) == shown, text


# --- the window of a personal chat -------------------------------------

WINDOW_TEXT = (
    "🗂 <b>План</b> · сегодня 3, завтра 1\n"
    "\n<b>ПТ · 16 окт</b> · сегодня\n"
    "• ⚠️ ср, 14 окт · занести справку\n"
    "• купить воду\n"
    "• 15:00 созвон\n"
    "<b>СБ · 17 окт</b>\n"
    "• ⏳ оплатить интернет\n"
    "<b>ВС · 18 окт</b>\n"
    "—\n"
    "\nПозже: 5 · без даты: 2 — /week, /dd"
)


async def test_a_window_of_three_days_counts_the_rest(env):
    """His own messages are not linked in a personal chat; «позже» and «без даты» are counts, not lists."""
    await put(env, [*PLAN[:9], *STUDY])  # no match and no routine: 18 is empty
    assert await service.summary_text(env.ctx, window=3) == WINDOW_TEXT


async def test_the_window_keeps_the_links_of_classes_and_works(env):
    await put(env, [
        item("пара", type=ItemType.EVENT, topic="itmo", start=at(16, 10), meta={"schedule_key": "m", "link": ZOOM}),
        item("лаба", type=ItemType.DEADLINE, topic="itmo", start=at(17), meta={"url": LMS}),
    ])
    text = await service.summary_text(env.ctx, window=2)
    assert f'• 10:00 <a href="{ZOOM}">пара</a>' in text and f'• ⏳ <a href="{LMS}">лаба</a>' in text
    assert SRC not in text


@pytest.mark.parametrize(("items", "tail"), [
    ([], None),
    ([item("потом", start=at(19))], "Позже: 1 — /week"),
    ([item("когда-нибудь")], "Без даты: 1 — /dd"),
])
async def test_the_window_says_only_the_counts_there_are(env, items, tail):
    await put(env, items)
    text = await service.summary_text(env.ctx, window=3)
    days = "🗂 <b>План</b> · сегодня 0, завтра 0\n\n" + "\n".join(
        f"<b>{d}</b>{' · сегодня' if n == 0 else ''}\n—" for n, d in enumerate(DAY_NAMES[:3]))
    assert text == (f"{days}\n\n{tail}" if tail else days)


async def test_the_window_has_the_lines_of_day_sections_and_counts_them(env):
    async def classes(ctx, day):
        return ["• 09:50 пара"] if day == ctx.clock.today() + timedelta(days=1) else []

    env.ctx.day_sections.append(classes)
    text = await service.summary_text(env.ctx, window=3)
    assert text.startswith("🗂 <b>План</b> · сегодня 0, завтра 1\n")
    assert "<b>СБ · 17 окт</b>\n• 09:50 пара\n<b>ВС · 18 окт</b>\n—" in text


async def test_a_long_window_fits_and_cuts_the_last_day_first_and_today_last(env):
    long = "с очень длинным названием, чтобы набрать текст на лимит сообщения"
    await put(env, [item(f"сегодня {n} {long}", start=at(16), msg_id=None) for n in range(3)])
    await put(env, [item(f"завтра {n} {long}", start=at(17), msg_id=None) for n in range(60)])
    await put(env, [item(f"послезавтра {n} {long}", start=at(18), msg_id=None) for n in range(40)])
    await put(env, [item(f"потом {n} {long}", start=at(19)) for n in range(5)])
    text = await service.summary_text(env.ctx, window=3)
    assert service.visible_len(text) <= service.LIMIT
    assert text.startswith("🗂 <b>План</b> · сегодня 3, завтра 60\n")  # the counts are of the plan, not of the cut
    assert text.endswith("\n\nПозже: 5 — /week")
    assert "<b>ВС · 18 окт</b>\n…показано 0 из 40" in text
    assert all(f"сегодня {n} " in text for n in range(3))
    tomorrow = text.split("<b>СБ · 17 окт</b>\n")[1].split("<b>ВС")[0].splitlines()
    assert len(tomorrow) > 1 and tomorrow[-1] == f"…показано {len(tomorrow) - 1} из 60"


def test_visible_length_counts_what_telegram_counts():
    assert service.visible_len('<b>a</b> &lt; <a href="https://x.y/zzzzzzzz">b</a>') == 5
    assert service.visible_len("🎓") == 2  # UTF-16 code units


async def test_off_switch_and_an_unbound_topic(env):
    await env.ctx.kv.set("plan_board", False)
    await env.board.refresh_job(env.ctx)
    assert env.tg.sent == []
    await env.ctx.kv.set("plan_board", True)
    await env.ctx.db.execute("DELETE FROM topics WHERE thread_id = 20")
    await env.board.refresh_job(env.ctx)
    (summary,) = env.tg.sent  # no itmo topic: never General instead
    assert summary.thread_id == 10 and summary.text.endswith("<b>ЧТ · 29 окт</b>\n—")


# --- the quiet topics: only these two sends get through -------------------------------------------------------

async def _quiet(env, method):
    seen = []

    async def make_request(bot, m):
        seen.append(m)
        return True

    await QuietTopics(env.ctx)(make_request, test_bot(), method)
    return seen[0]


async def test_quiet_lets_only_the_plan_message_of_that_topic_through(env):
    await env.ctx.topics.upsert(90, "бот")
    with plan_post("summary"):
        own = await _quiet(env, SendMessage(chat_id=CHAT, text="план", message_thread_id=10))
        other_topic = await _quiet(env, SendMessage(chat_id=CHAT, text="x", message_thread_id=20))
        photo = await _quiet(env, SendPhoto(chat_id=CHAT, photo=BufferedInputFile(b"x", "x.png"),
                                            message_thread_id=10))
    after = await _quiet(env, SendMessage(chat_id=CHAT, text="x", message_thread_id=10))
    assert own.message_thread_id == 10
    assert (other_topic.message_thread_id, photo.message_thread_id, after.message_thread_id) == (90, 90, 90)


@pytest.fixture
async def live(db, clock):
    board = BoardFeature(delay=None)
    e = await live_env(db, clock, features=[*load_features(("praise",)), board])
    e.board = board
    yield e
    await e.bot.session.close()


@pytest.mark.nonprod(feed=False)
async def test_on_the_prod_wiring_the_two_messages_reach_their_topics_and_nothing_else_does(live):
    await put(live, STUDY + PLAN)
    await live.board.refresh_job(live.ctx)
    await live.ctx.notifier.send("morning", "утро", topic="summary")  # anything else aimed at summary
    sends = live.session.sends()
    assert [(type(m).__name__, m.message_thread_id) for m in sends] == [
        ("SendMessage", 20), ("SendMessage", 10), ("SendMessage", BOT_THREAD)]
    await put(live, [item("ещё дело")])
    live.session.responses["EditMessageText"] = True
    await live.board.refresh_job(live.ctx)
    (edit,) = live.session.named("EditMessageText")
    assert edit.message_id == (await live.ctx.kv.get(service.STATE))["summary"]["id"]
    assert live.session.named("PinChatMessage") == []  # the owner pins them himself


async def test_the_bot_never_reads_its_own_message_as_plan(live):
    await live.board.refresh_job(live.ctx)
    board_id = (await live.ctx.kv.get(service.STATE))["summary"]["id"]
    forum = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")
    own = Message(message_id=board_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=MSK), chat=forum, from_user=BOT,
                  text="🗂 План\n\nСегодня · пт, 16 окт\n• купить воду", message_thread_id=10, is_topic_message=True)
    # The owner pins it: Telegram sends a service message «закрепил сообщение» with the bot's message inside.
    pinned = Message(message_id=board_id + 1, date=datetime(2026, 10, 16, 9, 1, tzinfo=MSK), chat=forum,
                     from_user=User(id=OWNER, is_bot=False, first_name="P"), pinned_message=own,
                     message_thread_id=10, is_topic_message=True)
    edited = own.model_copy(update={"edit_date": int(datetime(2026, 10, 16, 9, 2, tzinfo=MSK).timestamp())})
    before = len(live.session.calls)
    await live.dp.feed_update(live.bot, Update(update_id=1, message=pinned))
    await live.dp.feed_update(live.bot, Update(update_id=2, message=own))  # its own message, were it delivered
    await live.dp.feed_update(live.bot, Update(update_id=3, edited_message=edited))
    assert live.session.calls[before:] == []  # not a reaction, not a word
    assert await live.ctx.items.open_items() == []
    live.session.responses["GetChat"] = SimpleNamespace(pinned_message=own)
    assert await sync_pinned(live.ctx) is False  # the morning re-read of the pin skips the bot's message
    assert await live.ctx.items.open_items() == []


async def test_a_moved_topic_gets_the_message_and_the_old_one_goes(env):
    await env.board.refresh_job(env.ctx)
    old = env.tg.sent[1]
    await env.ctx.db.execute("DELETE FROM topics WHERE thread_id = 10")
    await env.ctx.topics.upsert(11, "summary")
    await put(env, PLAN[:3])
    await env.board.refresh_job(env.ctx)
    assert env.tg.sent[2].thread_id == 11 and old.msg_id in env.tg.deleted


async def test_only_changes_the_board_can_show_mark_it(env):
    async with env.ctx.actions.group("create", actor="bot") as g:
        await g.save(None, item("идея", type=ItemType.NOTE, topic="me"))
    assert not env.board.board(env.ctx).dirty
    async with env.ctx.actions.group("create", actor="bot") as g:  # a match: its day's count
        await g.save(None, item("Арсенал — Спартак", type=ItemType.EVENT, topic="sport", start=at(18, 19)))
    assert env.board.board(env.ctx).dirty


async def test_a_multi_day_event_stays_until_its_end(env):
    trip = item("поездка", type=ItemType.EVENT, start=at(14, 9), all_day=False)
    trip = trip.copy(end_at=at(18, 18))
    gone = item("встреча", type=ItemType.EVENT, start=at(14, 9), all_day=False).copy(end_at=at(14, 10))
    assert service._shown(env.ctx, trip) and not service._shown(env.ctx, gone)  # today is 16 Oct


async def test_an_ongoing_trip_is_on_each_of_its_days_without_the_overdue_mark(env):
    trip = item("поездка в Рязань", type=ItemType.EVENT, topic="fam", start=at(14))
    trip.end_at = at(18)
    await put(env, [trip])
    await env.board.refresh_job(env.ctx)
    text = in_thread(env, 10)[0].text
    assert "⚠️" not in text
    for day in ("ПТ · 16 окт</b> · сегодня", "СБ · 17 окт</b>", "ВС · 18 окт</b>"):
        assert f"<b>{day}\n• {mine('поездка в Рязань')}" in text
    assert "<b>ПН · 19 окт</b>\n—" in text


async def test_an_event_of_several_days_ahead_is_on_each_of_them(env):
    trip = item("сборы", type=ItemType.EVENT, topic="gym", start=at(20), msg_id=None)
    trip.end_at = at(22)
    await put(env, [trip])
    await env.board.refresh_job(env.ctx)
    text = in_thread(env, 10)[0].text
    for day in ("ВТ · 20 окт", "СР · 21 окт", "ЧТ · 22 окт"):
        assert f"<b>{day}</b>\n• сборы\n" in text
    assert "<b>ПТ · 23 окт</b>\n—" in text and "Позже" not in text


# --- the subject once and short -------------------------------------------------------------

ENG = "Инженерия программных систем"
STAT = "Математическая статистика"
GEO = "Теория графов"


async def subject_env(db, clock):
    env = await make_env(db, clock)
    await env.ctx.kv.set("state:subjects", {ENG: ["инжпрог"], STAT: ["статистика"], GEO: ["графы"]})
    await env.ctx.glossary.upsert_many({"инжпрог": ENG, "стата": STAT}, "user")
    return env


def study(title, subject):
    return Item(ItemType.DEADLINE, title, status=ItemStatus.ACTIVE, topic="itmo", subject=subject)


async def test_a_subject_the_title_names_by_his_short_is_not_repeated(db, clock):
    env = await subject_env(db, clock)
    naming = await service.naming(env.ctx)
    assert service.study_line(env.ctx, study("дз5 по инжпрогу", ENG), names=naming) == "дз5 по инжпрогу"


async def test_the_prefix_is_his_short_name(db, clock):
    env = await subject_env(db, clock)
    naming = await service.naming(env.ctx)
    assert service.study_line(env.ctx, study("лаба 2", STAT), names=naming) == "стата: лаба 2"


async def test_a_subject_without_a_short_keeps_its_full_name(db, clock):
    env = await subject_env(db, clock)
    naming = await service.naming(env.ctx)
    assert service.study_line(env.ctx, study("кр 1", GEO), names=naming) == f"{GEO}: кр 1"
    assert service.study_line(env.ctx, study("кр по теории графов", GEO), names=naming) == "кр по теории графов"


async def test_the_itmo_post_uses_the_short_names(db, clock):
    env = await subject_env(db, clock)
    text = service.itmo_text(env.ctx, [study("лаба 2", STAT), study("дз5 по инжпрогу", ENG)],
                             names=await service.naming(env.ctx))
    assert "стата: лаба 2" in text and ENG not in text and STAT not in text


async def test_one_overdue_deed_recorded_twice_is_one_warning(env):
    """Twins (his line and the site's, services/dedupe) are one ⚠️ line, as they are one line on their day."""
    await put(env, [item("занести справку", start=at(14)), item("справка - занести", start=at(14), msg_id=None)])
    await env.board.refresh_job(env.ctx)
    assert in_thread(env, 10)[0].text.count("⚠️") == 1
