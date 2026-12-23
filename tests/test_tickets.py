"""A person's ticket: /bug → a file in his own folder and a card with
that file in the owner's private chat; nothing of the owner's base in it; caps, quiet hours, /forget and /export."""

import asyncio
import io
import logging
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest
from aiogram.enums import MessageOriginType
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery
from aiogram.types import CallbackQuery, Message, MessageOriginUser, User

from planner import logtag
from planner.bot.handlers_core import CORE_HELP
from planner.bot.handlers_tickets import NO, YES
from planner.features import load_features
from planner.services import tickets
from planner.services.changes import announce_changes, render, ticket_fixes
from planner.services.access.lifetime import export_bytes
from planner.services.replies import CORE_PENDING
from planner.services.setting_save import save_setting
from planner.storage import log_tag, user_dir
from tests.integration.conftest import make_live  # noqa: F401 - the fixture, for the tests below
from tests.integration.harness import OWNER, WHEN, private
from tests.integration.test_guest_edges import UID, admit, full_help, guest_live, say_as
from tests.tg_session import BOT_USER

OWNER_MARK = "ВЛАДЕЛЕЦ-МАРКЕР-41"
GUEST_MARK = "ГОСТЬ-МАРКЕР-17"
SECRET = "pw-ОЧЕНЬ-СЕКРЕТНО"


async def live_guest(make_live, tmp_path):  # noqa: F811
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    return live, guest


def ticket(tmp_path, uid: int, n: int) -> str:
    return (user_dir(tmp_path, uid) / "tickets" / f"{n}.md").read_text(encoding="utf-8")


# --- the file: what his own base says, nothing of the owner's ---

async def fill_both_bases(live, guest) -> None:
    now = live.clock.now().isoformat()
    owner = live.ctx  # the owner's base full of his own: a turn, a journal row, a proactive row, a setting
    await owner.db.execute("INSERT INTO assistant_turns (chat_id, role, text, created_at) VALUES (1, 'user', ?, ?)",
                           (OWNER_MARK, now))
    await owner.db.execute("INSERT INTO journal (ts, group_id, action, after, actor) VALUES (?, 'g', 'add', ?, 'user')",
                           (now, OWNER_MARK))
    await owner.db.execute("INSERT INTO proactive_log (ts, day, kind, sent) VALUES (?, ?, ?, 1)",
                           (now, now[:10], OWNER_MARK))
    await owner.kv.set("market_shares", [OWNER_MARK])
    await guest.db.execute("INSERT INTO assistant_turns (chat_id, role, text, created_at) VALUES (?, 'user', ?, ?)",
                           (UID, GUEST_MARK, now))
    await guest.db.execute("INSERT INTO journal (ts, group_id, action, after, actor) VALUES (?, 'h', 'add', ?, 'bot')",
                           (now, GUEST_MARK + "-журнал"))
    await guest.db.execute("INSERT INTO proactive_log (ts, day, kind, sent, reason) VALUES (?, ?, 'morning', 0, "
                           "'quiet_hours')", (now, now[:10]))
    await guest.db.execute("INSERT INTO usage_events (at, kind, key) VALUES (?, 'error', 'error:keyerror_cap')",
                           (now,))
    await guest.kv.set("morning_time", "09:15")


async def test_his_ticket_is_his_base_only(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await fill_both_bases(live, guest)
    written = await tickets.write(guest, tickets.Complaint("утро пришло пустое", quoted="утро: пусто"))
    assert written == (1, user_dir(tmp_path, UID) / "tickets" / "1.md")
    text = ticket(tmp_path, UID, 1)
    head = text.split("---")[1]
    for field in ("state: open", "opened: 2026-10-16 12:00", "version: локально", "fixed_in:"):
        assert field in head
    for what in ("утро пришло пустое", "утро: пусто", GUEST_MARK, GUEST_MARK + "-журнал",
                 "morning: нет (quiet_hours)", "error:keyerror_cap", 'morning_time: "09:15"', log_tag(UID),
                 "journalctl"):
        assert what in text, what
    assert OWNER_MARK not in text and str(UID) not in text  # nothing of the owner's base; his tag, not his id


async def test_the_version_comes_from_the_deploy(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    live.ctx.shared_path(".version").write_text("2026.11.20-3 abc1234 fix: something\n", encoding="utf-8")
    await tickets.write(guest, tickets.Complaint("раз"))
    assert "version: 2026.11.20-3 abc1234\n" in ticket(tmp_path, UID, 1)


async def test_five_a_day_for_a_person_none_for_the_owner(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    for n in range(1, 6):
        assert (await tickets.write(guest, tickets.Complaint(f"раз {n}")) or (0,))[0] == n
    assert await tickets.write(guest, tickets.Complaint("шестой")) is None
    assert not (user_dir(tmp_path, UID) / "tickets" / "6.md").exists()
    live.clock.set(live.clock.now() + timedelta(days=1))
    assert (await tickets.write(guest, tickets.Complaint("назавтра")) or (0,))[0] == 6
    for _ in range(7):
        assert await tickets.write(live.ctx, tickets.Complaint("проверка")) is not None
    assert len(list(live.ctx.path("tickets").glob("*.md"))) == 7


async def test_a_long_complaint_is_cut_with_a_mark(make_live, tmp_path):  # noqa: F811
    _, guest = await live_guest(make_live, tmp_path)
    await tickets.write(guest, tickets.Complaint("я" * 2500))
    text = ticket(tmp_path, UID, 1)
    assert "я" * 2000 in text and "я" * 2001 not in text and "обрезано: было 2500 знаков" in text


async def test_secrets_in_settings_are_masked(make_live, tmp_path):  # noqa: F811
    _, guest = await live_guest(make_live, tmp_path)
    await guest.kv.set("class_links", {"стата": f"https://example.test/j?pwd={SECRET}"})
    await guest.db.execute("INSERT INTO settings (key, value) VALUES ('mail_password', ?)", (f'"{SECRET}"',))
    await guest.db.execute("INSERT INTO settings (key, value) VALUES ('itmo_token', ?)", (f'"{SECRET}"',))
    await tickets.write(guest, tickets.Complaint("посмотри"))
    text = ticket(tmp_path, UID, 1)
    assert SECRET not in text
    for key in ("class_links", "mail_password", "itmo_token"):
        assert f"- {key}: {tickets.MASK}" in text


async def test_the_complaint_is_never_in_the_log(make_live, tmp_path, caplog):  # noqa: F811
    _, guest = await live_guest(make_live, tmp_path)
    caplog.set_level(logging.DEBUG)
    await tickets.write(guest, tickets.Complaint(f"{GUEST_MARK} всё сломалось"))
    assert GUEST_MARK not in caplog.text and "ticket 1 filed" in caplog.text


async def test_his_tagged_log_lines_go_into_his_ticket(make_live, tmp_path):  # noqa: F811
    _, guest = await live_guest(make_live, tmp_path)
    logger = logging.getLogger("tests.tickets.lines")
    logger.addHandler(logtag.BUFFER)
    logger.setLevel(logging.INFO)
    try:
        with logtag.tagged(log_tag(UID)):
            logger.info("his line")
        logger.info("the owner's line")
    finally:
        logger.removeHandler(logtag.BUFFER)
    await tickets.write(guest, tickets.Complaint("раз"))
    text = ticket(tmp_path, UID, 1)
    assert "his line" in text and "the owner's line" not in text


async def test_forget_takes_the_tickets_export_has_them(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await tickets.write(guest, tickets.Complaint("раз"))
    folder = user_dir(tmp_path, UID)
    assert "tickets/1.md" in zipfile.ZipFile(io.BytesIO(export_bytes(folder))).namelist()

    await say_as(live, UID, "/forget")
    await live.press("acc:fg", under=1, chat=private(UID), thread=None, user=UID)
    assert not (folder / "tickets").exists()


FACT = "ФАКТ-ПАМЯТИ-93"


async def remember_facts(ctx) -> None:
    """His facts the three ways they reach the base: the setting, its journal group, that group's /undo."""
    await save_setting(ctx, "memory_facts", [{"text": FACT, "at": "2026-10-16", "source": "said"}])
    await ctx.actions.undo()
    await save_setting(ctx, "memory_facts", [{"text": FACT + "-снова", "at": "2026-10-16", "source": "said"}])
    await ctx.kv.set("memory_refused", [{"text": FACT + "-отвергнут", "at": "2026-10-16"}])
    await save_setting(ctx, "morning_time", "09:15")


@pytest.mark.parametrize("who", ["owner", "guest"])
async def test_what_he_told_the_bot_to_remember_is_never_in_a_ticket(make_live, tmp_path, who):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    ctx = live.ctx if who == "owner" else guest
    await remember_facts(ctx)
    written = await tickets.write(ctx, tickets.Complaint("посмотри"))
    assert written is not None
    text = written[1].read_text(encoding="utf-8")
    assert FACT not in text and "memory_facts" not in text and "memory_refused" not in text
    assert "morning_time" in text  # the other settings and their journal rows stay


def test_the_ring_buffer_keeps_a_persons_tagged_lines():
    buffer = logtag.TagBuffer()
    logger = logging.getLogger("tests.tickets.buffer")
    logger.addHandler(buffer)
    logger.setLevel(logging.INFO)
    try:
        logger.info("untagged: the owner's")
        with logtag.tagged("uaaaa0001"):
            for n in range(logtag.KEEP + 5):
                logger.info("line %d", n)
            try:
                raise KeyError("x" * 10_000)
            except KeyError:
                logger.exception("failed")
        with logtag.tagged("ubbbb0002"):
            logger.info("another")
    finally:
        logger.removeHandler(buffer)
    lines = buffer.tail("uaaaa0001")
    assert len(lines) == logtag.KEEP and "line 6" in lines[0] and "failed" in lines[-1]
    assert len(lines[-1]) <= logtag.TRACE + 200  # the traceback's tail only
    assert len(buffer.tail("ubbbb0002")) == 1
    assert not any("untagged" in line for line in lines)
    assert buffer.tail("uaaaa0001", now=buffer.lines["uaaaa0001"][-1][0] + logtag.WINDOW + 1) == []


# --- the way in (/bug, a reply, a forward) and the card in the owner's private chat ---

PREVIEW = "Владельцу уйдёт: "  # how the preview begins; what it names, below
SEND, ONLY = "tk:send", "tk:only"


def preview_of(live, since: int, chat: int = UID) -> int:
    """The id of the one preview the guest got since the mark."""
    (shown,) = [m for m in live.api.sends(chat=chat, since=since) if m.text.startswith(PREVIEW)]
    assert [(b.text, b.callback_data) for b in shown.reply_markup.inline_keyboard[0]] == [
        ("Отправить", SEND), ("Только жалобу", ONLY)]
    return live.api.msg_id(shown)


async def tap(live, data: str, under: int, uid: int = UID) -> None:
    await live.press(data, under=under, chat=private(uid), thread=None, user=uid)


def edited(live, since: int) -> list[str]:
    return [m.text for m in live.api.named("EditMessageText", since=since)]


async def bug(live, text: str, data: str = SEND, **kw) -> int:
    """A guest's /bug and the button under its preview; the preview's id."""
    mark = live.api.mark()
    await say_as(live, UID, text, **kw)
    under = preview_of(live, mark)
    await tap(live, data, under)
    return under

def documents(live, chat: int, since: int = 0) -> list:
    return [m for m in live.api.named("SendDocument", since=since) if m.chat_id == chat]


async def test_a_guests_bug_is_a_card_and_the_file_for_the_owner(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await fill_both_bases(live, guest)
    bot_said = Message(message_id=77, date=WHEN, chat=private(UID), from_user=BOT_USER, text="утро: пусто")
    mark = live.api.mark()
    await bug(live, "/bug утро пришло пустое", reply_to=bot_said)

    (shown,) = live.api.texts(chat=UID, since=mark)
    assert shown.startswith(PREVIEW)
    assert edited(live, mark) == [tickets.SENT.format(n=1)]
    text = ticket(tmp_path, UID, 1)
    assert "утро: пусто" in text and OWNER_MARK not in text and str(UID) not in text
    (card,) = [t for t in live.api.texts(chat=OWNER, since=mark) if "🐞" in t]
    assert len(card.splitlines()) <= 10 and f"id {UID}" in card and "Тикет 1" in card
    assert "утро пришло пустое" in card and log_tag(UID) in card
    (doc,) = documents(live, OWNER, mark)
    assert doc.document.filename == "ticket-1.md"
    assert live.api.texts(chat=live.ctx.owner.chat_id, since=mark) == []  # not the planner group


async def test_the_sixth_bug_a_day_gets_no_card_the_owners_always_go(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    for n in range(1, 6):
        await bug(live, f"/bug раз {n}")
    mark = live.api.mark()
    await bug(live, "/bug шестой")
    assert edited(live, mark) == [tickets.ENOUGH]
    assert live.api.texts(chat=OWNER, since=mark) == [] and documents(live, OWNER, mark) == []

    for n in range(7):  # the owner, in his private chat: every one goes
        mark = live.api.mark()
        await live.say(f"/bug проверка {n}", chat=private(OWNER), thread=None)
        assert live.api.texts(chat=OWNER, since=mark)[-1] == tickets.SENT.format(n=6 + n)
        assert len(documents(live, OWNER, mark)) == 1


async def test_in_the_owners_quiet_hours_the_card_waits(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    await live.ctx.kv.set("quiet_hours", "11:00-13:00")  # 12:00 now
    mark = live.api.mark()
    await bug(live, "/bug ночью сломалось")
    assert edited(live, mark) == [tickets.HELD.format(n=1)]
    assert live.api.texts(chat=OWNER, since=mark) == [] and documents(live, OWNER, mark) == []
    assert await tickets.flush(live.ctx) == 0  # still quiet

    live.clock.set(live.clock.now() + timedelta(hours=1, minutes=1))
    await live.ctx.access.daily()  # the backstop; the timer does the same at 13:00
    assert any("Тикет 1" in t for t in live.api.texts(chat=OWNER, since=mark))
    assert len(documents(live, OWNER, mark)) == 1
    assert await live.ctx.kv.get(tickets.WAITING) is None


async def test_held_cards_get_a_timer_at_the_end_of_the_quiet_hours(make_live, tmp_path):  # noqa: F811
    live = await make_live()
    jobs: list[dict] = []

    class Sched:
        def add_job(self, func, trigger, **kw):
            jobs.append({"func": func, "trigger": trigger, **kw})

    live.ctx.scheduler = type("S", (), {"sched": Sched(), "shutdown": lambda self: None})()
    await live.ctx.kv.set("quiet_hours", "11:00-13:00")
    await live.say("/bug проверка", chat=private(OWNER), thread=None)
    (job,) = jobs
    assert job["func"] is tickets.flush and job["id"] == tickets.TIMER and job["trigger"] == "date"
    assert job["run_date"] == live.clock.now().replace(hour=13, minute=0, second=5, microsecond=0)


async def test_a_card_that_failed_is_kept_for_later(make_live, tmp_path, monkeypatch):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)

    async def refused(*args, **kwargs):
        raise RuntimeError("Forbidden")

    monkeypatch.setattr("planner.services.tickets.ping_owner", refused)
    mark = live.api.mark()
    await bug(live, "/bug не дошло")
    assert edited(live, mark) == [tickets.LATER.format(n=1)]
    monkeypatch.undo()
    assert await tickets.flush(live.ctx) == 1 and len(documents(live, OWNER, mark)) == 1


async def test_a_held_card_of_a_person_who_forgot_himself_is_dropped(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    await live.ctx.kv.set("quiet_hours", "11:00-13:00")
    await bug(live, "/bug раз")
    await say_as(live, UID, "/forget")
    await live.press("acc:fg", under=1, chat=private(UID), thread=None, user=UID)
    await live.ctx.kv.set("quiet_hours", "23:30-08:00")
    mark = live.api.mark()
    assert await tickets.flush(live.ctx) == 1  # nothing to send: gone
    assert live.api.sends(since=mark) == [] and await live.ctx.kv.get(tickets.WAITING) is None


async def test_a_bare_bug_asks_for_one_message(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    mark = live.api.mark()
    await say_as(live, UID, "/bug")
    (ask,) = live.api.sends(chat=UID, since=mark)
    assert ask.text == tickets.ASK
    mark = live.api.mark()
    await say_as(live, UID, "утро не пришло", reply_to=live.api.msg_id(ask))
    await tap(live, SEND, preview_of(live, mark))
    assert edited(live, mark) == [tickets.SENT.format(n=1)]
    assert "утро не пришло" in ticket(tmp_path, UID, 1)
    assert await guest.db.fetchall("SELECT 1 FROM assistant_turns") == []  # not a question for the model


async def test_a_forward_of_the_bots_message_asks_whether_it_is_a_complaint(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    bot = User(id=live.bot.id, is_bot=True, first_name="planner")
    forward = Message(message_id=900, date=WHEN, chat=private(UID), from_user=User(id=UID, is_bot=False,
                      first_name="Гость"), text="напомню в 25:00",
                      forward_origin=MessageOriginUser(type=MessageOriginType.USER, date=WHEN, sender_user=bot))
    mark = live.api.mark()
    await live.feed("message", forward)
    (question,) = live.api.sends(chat=UID, since=mark)
    assert question.text == tickets.IS_IT
    assert [b.callback_data for b in question.reply_markup.inline_keyboard[0]] == [YES, NO]
    assert await guest.items.open_items() == []  # not read as news, not a question for the model
    assert await guest.db.fetchall("SELECT 1 FROM assistant_turns") == []

    shown = Message(message_id=live.api.msg_id(question), date=WHEN, chat=private(UID), from_user=BOT_USER,
                    text=tickets.IS_IT, reply_to_message=forward)
    mark = live.api.mark()
    await live._callback(shown, NO, UID)
    assert not (user_dir(tmp_path, UID) / "tickets").exists()
    await live._callback(shown, YES, UID)
    assert edited(live, mark)[-1].startswith(PREVIEW)  # the question turns into the preview
    assert not (user_dir(tmp_path, UID) / "tickets").exists()
    await tap(live, SEND, shown.message_id)
    assert "напомню в 25:00" in ticket(tmp_path, UID, 1)
    assert len(documents(live, OWNER, mark)) == 1


async def test_the_card_is_escaped_and_redacted(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    mark = live.api.mark()
    await bug(live, "/bug <b>утро</b> & карта 4276 1234 5678 9010, код: 482913")
    (card,) = [t for t in live.api.texts(chat=OWNER, since=mark) if "🐞" in t]
    assert "&lt;b&gt;утро&lt;/b&gt; &amp; карта [карта], код: [код]" in card
    text = ticket(tmp_path, UID, 1)
    assert "4276" not in text and "482913" not in text


async def test_a_burst_of_bugs_is_capped_too(make_live, tmp_path, monkeypatch):  # noqa: F811
    """Updates run as tasks: eight /bug at once while the first card is still on its way are five tickets and
    «На сегодня хватит…» for the rest."""
    live, _ = await live_guest(make_live, tmp_path)
    real = tickets.ping_owner

    async def slow(*args, **kwargs):
        await asyncio.sleep(0.05)
        return await real(*args, **kwargs)

    monkeypatch.setattr("planner.services.tickets.ping_owner", slow)
    mark = live.api.mark()
    for n in range(8):
        await say_as(live, UID, f"/bug спам {n}")
    unders = [live.api.msg_id(m) for m in live.api.sends(chat=UID, since=mark) if m.text.startswith(PREVIEW)]
    await asyncio.gather(*(tap(live, SEND, under) for under in unders))
    assert len(documents(live, OWNER, mark)) == 5
    replies = edited(live, mark)
    assert sorted(r == tickets.ENOUGH for r in replies) == [False] * 5 + [True] * 3
    assert len(list((user_dir(tmp_path, UID) / "tickets").glob("*.md"))) == 5


async def test_bug_is_in_a_guests_help_not_in_the_owners(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    assert "/bug" in await full_help(live, UID)
    assert "/bug" not in "\n".join(CORE_HELP)  # the owner's list is as it was


def test_the_consent_says_the_owner_keeps_a_copy_of_a_complaint():
    from planner.services.access import CONSENT_FULL

    assert "Жалоба (/bug) уходит владельцу с тем, что ты сам выберешь, и остаётся у него" in CONSENT_FULL
    assert tickets.PREVIEW and tickets.ONLY  # «что сам выберешь»: the preview with «Отправить» / «Только жалобу»


async def test_the_answer_to_a_bare_bug_survives_a_restart(make_live, tmp_path):  # noqa: F811
    """The handler is every context's from its build (CORE_PENDING), not only the one /bug ran in."""
    live, guest = await live_guest(make_live, tmp_path)
    mark = live.api.mark()
    await say_as(live, UID, "/bug")
    (ask,) = live.api.sends(chat=UID, since=mark)
    assert "текстом" in ask.text  # a screenshot is not taken as the answer
    guest.pending_handlers = dict(CORE_PENDING)  # as a context built anew after a restart has them
    assert tickets.PENDING in CORE_PENDING
    mark = live.api.mark()
    await say_as(live, UID, "утро не пришло", reply_to=live.api.msg_id(ask))
    await tap(live, SEND, preview_of(live, mark))
    assert edited(live, mark) == [tickets.SENT.format(n=1)]
    assert await guest.db.fetchall("SELECT 1 FROM assistant_turns") == []


async def test_a_card_refused_in_the_day_is_tried_again_in_minutes(make_live, monkeypatch):  # noqa: F811
    """Outside the quiet hours a refused card is retried in RETRY, not after the next quiet hours."""
    live = await make_live()
    jobs: list[dict] = []

    class Sched:
        def add_job(self, func, trigger, **kw):
            jobs.append({"func": func, "trigger": trigger, **kw})

    live.ctx.scheduler = type("S", (), {"sched": Sched(), "shutdown": lambda self: None})()

    async def refused(*args, **kwargs):
        raise RuntimeError("Forbidden")

    monkeypatch.setattr("planner.services.tickets.ping_owner", refused)
    await live.say("/bug проверка", chat=private(OWNER), thread=None)
    assert [j["run_date"] for j in jobs] == [live.clock.now() + tickets.RETRY]
    assert await tickets.flush(live.ctx) == 0  # refused again: once more in RETRY
    assert len(jobs) == 2 and jobs[-1]["run_date"] == live.clock.now() + tickets.RETRY
    monkeypatch.undo()
    assert await tickets.flush(live.ctx) == 1 and await live.ctx.kv.get(tickets.WAITING) is None


# --- the fix tells the author, the owner answers or closes, /tickets ---

def cards(live) -> list:
    return [m for m in live.api.sends(chat=OWNER) if "🐞" in (getattr(m, "text", None) or "")]


def pend(live, text: str) -> None:
    (Path(live.ctx.settings.data_dir) / ".changes_pending").write_text(text, encoding="utf-8")


async def test_a_fix_line_tells_the_author_one_line_not_the_owner(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    await bug(live, "/bug утро пустое")
    mark = live.api.mark()
    pend(live, "version 2026.11.21-1\n- утро теперь не пустое\ntech 0\nticket 1\nticket 99\n")  # 99: nobody's
    await announce_changes(live.ctx)
    assert live.api.texts(chat=UID, since=mark) == [tickets.FIXED_LINE.format(n=1, version="2026.11.21-1")]
    owner_said = "\n".join(live.api.texts(chat=OWNER, since=mark) + live.api.texts(chat=live.ctx.owner.chat_id,
                                                                                  since=mark))
    assert "утро теперь не пустое" in owner_said and "тикет" not in owner_said.lower()
    head = tickets.head(user_dir(tmp_path, UID) / "tickets" / "1.md")
    assert head["state"] == "closed" and head["fixed_in"] == "2026.11.21-1"
    mark = live.api.mark()
    await announce_changes(live.ctx)  # nothing is told twice
    assert live.api.texts(chat=UID, since=mark) == []


async def test_in_the_authors_quiet_hours_the_line_waits_for_the_morning(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await bug(live, "/bug раз")
    await guest.kv.set("quiet_hours", "11:00-13:00")  # 12:00 now: his night, not the owner's
    mark = live.api.mark()
    pend(live, "version v9\n- чинка\nticket 1\n")
    await announce_changes(live.ctx)
    assert live.api.texts(chat=UID, since=mark) == []
    assert tickets.head(user_dir(tmp_path, UID) / "tickets" / "1.md")["state"] == "fixed"
    live.clock.set(live.clock.now() + timedelta(hours=1, minutes=1))
    await announce_changes(live.ctx)
    assert live.api.texts(chat=UID, since=mark) == [tickets.FIXED_LINE.format(n=1, version="v9")]


def test_the_owners_line_does_not_show_a_ticket():
    assert "ticket" not in (render("version v1\n- новое\ntech 1\nticket 7\n") or "")
    assert ticket_fixes("version a\nticket 7\nversion b\nticket 8\nticket x\n") == [(7, "a"), (8, "b")]


async def test_answer_goes_to_the_author_only(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    await bug(live, "/bug странно")
    (card,) = cards(live)
    mark = live.api.mark()
    await live.press_label("Ответить", under=card, user=OWNER)
    (ask,) = live.api.sends(chat=OWNER, since=mark)
    assert "Тикет 1" in ask.text
    mark = live.api.mark()
    await live.say("посмотрю <завтра>", chat=private(OWNER), thread=None, reply_to=live.api.msg_id(ask))
    assert live.api.texts(chat=UID, since=mark) == ["Владелец ответил на тикет 1:\nпосмотрю &lt;завтра&gt;"]
    assert live.api.texts(chat=OWNER, since=mark) == [tickets.REPLIED]
    assert not any(m.chat_id not in (UID, OWNER) for m in live.api.sends(since=mark))  # not the groupmates' chat
    assert tickets.head(user_dir(tmp_path, UID) / "tickets" / "1.md")["state"] == "open"


async def test_close_tells_the_author_he_looked_quiet_close_does_not(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    await bug(live, "/bug первый")
    await bug(live, "/bug второй")
    both = cards(live)
    mark = live.api.mark()
    await live.press_label("Закрыть", under=both[0], user=OWNER)
    assert live.api.texts(chat=UID, since=mark) == [tickets.SEEN_LINE.format(n=1)]
    mark = live.api.mark()
    await live.press_label("Молча", under=both[1], user=OWNER)
    assert live.api.texts(chat=UID, since=mark) == []
    folder = user_dir(tmp_path, UID) / "tickets"
    assert tickets.head(folder / "1.md")["state"] == tickets.head(folder / "2.md")["state"] == "closed"
    mark = live.api.mark()
    pend(live, "version v1\n- чинка\nticket 1\n")  # closed ones are not told again
    await announce_changes(live.ctx)
    assert live.api.texts(chat=UID, since=mark) == []


async def test_tickets_command_owner_all_open_guest_his_own(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    await bug(live, "/bug у гостя что-то не так с утром")
    await live.say("/bug у владельца своё", chat=private(OWNER), thread=None)
    mark = live.api.mark()
    await live.say("/tickets", chat=private(OWNER), thread=None)
    (listing,) = live.api.texts(chat=OWNER, since=mark)
    rows = listing.splitlines()
    assert len(rows) == 2 and rows[0].startswith(f"1 · {log_tag(UID)} · ") and "у гостя что-то не так" in rows[0]
    assert rows[1].startswith("2 · ") and "у владельца своё" in rows[1]
    mark = live.api.mark()
    await say_as(live, UID, "/tickets")
    (mine,) = live.api.texts(chat=UID, since=mark)
    assert mine.count("\n") == 0 and "у гостя" in mine and "владельца" not in mine
    await say_as(live, UID, "/tickets")  # none left: after the close
    await live.press_label("Молча", under=cards(live)[0],
                           user=OWNER)
    mark = live.api.mark()
    await say_as(live, UID, "/tickets")
    assert live.api.texts(chat=UID, since=mark) == [tickets.NONE_OPEN]


# --- a guest sees what would leave before it leaves ---

async def test_a_guests_bug_waits_for_his_button(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    mark = live.api.mark()
    await say_as(live, UID, "/bug утро пришло пустое")
    preview_of(live, mark)
    assert len(live.api.texts(chat=UID, since=mark)) == 1
    assert live.api.texts(chat=OWNER, since=mark) == [] and documents(live, OWNER, mark) == []
    assert not (user_dir(tmp_path, UID) / "tickets").exists()


async def test_only_the_complaint_is_the_header_and_the_complaint(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await fill_both_bases(live, guest)
    await guest.db.execute("INSERT INTO captures (chat_id, src_msg_id, src_topic, src_date, topic, lines, text, state, "
                           "created_at) VALUES (?, 1, 'asks', '2026-10-16', 'itmo', '[]', ?, 'recorded', ?)",
                           (UID, GUEST_MARK + "-квитанция", live.clock.now().isoformat()))
    mark = live.api.mark()
    await bug(live, "/bug утро пришло пустое", ONLY)
    assert edited(live, mark) == [tickets.SENT.format(n=1)] and len(documents(live, OWNER, mark)) == 1
    text = ticket(tmp_path, UID, 1)
    assert [line for line in text.split("---", 2)[2].split("\n") if line] == [
        f"# Тикет 1 · {log_tag(UID)}", "## Жалоба", "утро пришло пустое"]
    assert "state: open" in text and f"author: {log_tag(UID)}" in text
    assert GUEST_MARK not in text and "journalctl" not in text and "morning_time" not in text


async def test_only_the_complaint_keeps_the_message_he_pointed_at(make_live, tmp_path):  # noqa: F811
    """A forward has no words of his: the bot's message he sent is the complaint (the card quotes it too)."""
    live, guest = await live_guest(make_live, tmp_path)
    await fill_both_bases(live, guest)
    bot_said = Message(message_id=77, date=WHEN, chat=private(UID), from_user=BOT_USER, text="утро: пусто")
    await bug(live, "/bug вот это", ONLY, reply_to=bot_said)
    text = ticket(tmp_path, UID, 1)
    assert "## Сообщение бота\nутро: пусто" in text and "## Обороты" not in text and GUEST_MARK not in text


async def test_a_double_tap_files_one_ticket(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    mark = live.api.mark()
    await say_as(live, UID, "/bug раз")
    under = preview_of(live, mark)
    await asyncio.gather(tap(live, SEND, under), tap(live, SEND, under), tap(live, ONLY, under))
    assert len(documents(live, OWNER, mark)) == 1
    assert [p.name for p in (user_dir(tmp_path, UID) / "tickets").glob("*.md")] == ["1.md"]
    assert edited(live, mark) == [tickets.SENT.format(n=1)]  # the late taps leave the answer standing


async def test_the_button_survives_a_restart_a_lost_complaint_says_so(make_live, tmp_path):  # noqa: F811
    """The complaint waits in his base (pending_inputs), redacted; when it is gone, the press says to send /bug again.
    A text reply to the preview is not taken for anything of the ticket's."""
    live, guest = await live_guest(make_live, tmp_path)
    mark = live.api.mark()
    await say_as(live, UID, "/bug карта 4276 1234 5678 9010")
    under = preview_of(live, mark)
    row = await guest.pending.get(UID, under)
    assert row is not None and "[карта]" in row.payload["text"] and "4276" not in str(row.payload)
    assert row.kind not in guest.pending_handlers
    guest.extras.clear()  # nothing of it lives in memory
    mark = live.api.mark()
    await tap(live, SEND, under)
    assert edited(live, mark) == [tickets.SENT.format(n=1)]

    mark = live.api.mark()
    await tap(live, SEND, under + 1000)
    assert [m.text for m in live.api.named("AnswerCallbackQuery", since=mark)] == ["Устарело, пришли /bug ещё раз."]
    assert documents(live, OWNER, mark) == [] and edited(live, mark) == []


async def test_the_owners_bug_has_no_preview(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    mark = live.api.mark()
    await live.say("/bug проверка", chat=private(OWNER), thread=None)
    assert not any(t.startswith(PREVIEW) for t in live.api.texts(chat=OWNER, since=mark))
    assert live.api.texts(chat=OWNER, since=mark)[-1] == tickets.SENT.format(n=1)
    assert len(documents(live, OWNER, mark)) == 1
    assert "## Обороты с ассистентом" in (live.ctx.path("tickets") / "1.md").read_text(encoding="utf-8")


async def test_a_press_telegram_no_longer_lets_answer_still_files(make_live, tmp_path, monkeypatch):  # noqa: F811
    """A press handled late (a restart, a deploy): answering it is refused, the complaint is filed all the same."""
    live, _ = await live_guest(make_live, tmp_path)
    mark = live.api.mark()
    await say_as(live, UID, "/bug раз")
    under = preview_of(live, mark)

    async def too_old(self, *args, **kwargs):
        raise TelegramBadRequest(method=AnswerCallbackQuery(callback_query_id="1"), message="query is too old")

    monkeypatch.setattr(CallbackQuery, "answer", too_old)
    await tap(live, SEND, under)
    assert len(documents(live, OWNER, mark)) == 1 and edited(live, mark) == [tickets.SENT.format(n=1)]


# the preview's word for each «## section» the file may carry: a new section needs its word here and in the preview
NAMED = {
    "Жалоба": "жалоба",
    "Сообщение бота": "то сообщение бота",
    "Обороты с ассистентом, 24 ч": "диалог за сутки",
    "Квитанции, последние 5": "последние 5 квитанций",
    "Журнал, 10 групп": "журнал изменений (было и стало)",
    "Проактив, 48 ч": "что бот писал сам за 48 часов",
    "Ошибки, 24 ч": "ошибки за сутки",
    "Настройки не по умолчанию": "настройки не по умолчанию",
    "Лог процесса, 30 мин (UTC)": "строки лога о тебе за 30 минут",
    "Для сервера": "команда поиска в логе сервера",
}


@pytest.mark.parametrize("quoted", [False, True])
@pytest.mark.parametrize("data", [SEND, ONLY])
async def test_the_preview_names_every_section_the_file_carries(make_live, tmp_path, data, quoted):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await fill_both_bases(live, guest)
    kw = {"reply_to": Message(message_id=77, date=WHEN, chat=private(UID), from_user=BOT_USER,
                              text="утро: пусто")} if quoted else {}
    mark = live.api.mark()
    await say_as(live, UID, "/bug пусто", **kw)
    under = preview_of(live, mark)
    (shown,) = live.api.texts(chat=UID, since=mark)
    full, only = shown.split("\n")
    assert only.startswith("«Только жалобу»: ")
    line = only if data == ONLY else full
    await tap(live, data, under)
    sections = [row[3:] for row in ticket(tmp_path, UID, 1).split("\n") if row.startswith("## ")]
    assert {name for name in NAMED.values() if name in line} == {NAMED[title] for title in sections}
    assert ("Сообщение бота" in sections) is quoted


async def test_a_secret_setting_is_masked_in_the_journal_too(make_live, tmp_path):  # noqa: F811
    """The journal keeps a setting's two values, and so does its /undo: a secret's are masked as in the settings."""
    _, guest = await live_guest(make_live, tmp_path)
    await save_setting(guest, "class_links", {"стата": f"https://example.test/j?pwd={SECRET}-1"})
    await save_setting(guest, "class_links", {"стата": f"https://example.test/j?pwd={SECRET}-2"})
    await guest.actions.undo()
    await save_setting(guest, "morning_time", "09:15")
    written = await tickets.write(guest, tickets.Complaint("посмотри"))
    assert written is not None
    text = written[1].read_text(encoding="utf-8")
    journal = text.split("## Журнал, 10 групп")[1].split("\n## ")[0]
    assert SECRET not in text
    assert " undo #" in journal and '"key": "class_links"' in journal and tickets.MASK in journal
    assert '"value": "09:15"' in journal  # the other settings keep their values
