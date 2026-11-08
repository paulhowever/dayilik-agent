"""History questions: the FTS index, the TextSearch port, the tools the assistant's own call picks, the second
call only when something was found, the token sublimit, message links, docs never."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from planner.migrations import CORE_MIGRATIONS, migrate
from planner.models import Item, ItemStatus, ItemType
from planner.repo.search import fts_query
from planner.services import assistant, capture, history
from planner.settings import validate_setting
from tests.fakes import CHAT, make_env, make_msg, test_bot

MSK = ZoneInfo("Europe/Moscow")
BOT = 90
NONE = {"action": "none", "action_arg": "", "tool": "none", "tool_query": "", "tool_topic": "", "tool_from": "",
        "tool_to": ""}


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    await e.ctx.topics.upsert(BOT, "бот")
    e.llm.responses["history_answer"] = lambda content: {"text": "в среду, 14 октября"}
    return e


def tool(name, query="", topic="", start="", end=""):
    return lambda content: {**NONE, "text": "ищу", "tool": name, "tool_query": query, "tool_topic": topic,
                            "tool_from": start, "tool_to": end}


async def note(env, text, msg_id, *, thread_id, topic, day=14):
    await env.ctx.intake.handle_message(make_msg(text, msg_id=msg_id, thread_id=thread_id, topic=topic,
                                                 date=datetime(2026, 10, day, 11, 0, tzinfo=MSK)))


def at(day, hour=0):
    return datetime.combine(date(2026, 10, day), time(hour), tzinfo=MSK)


async def item(env, title, *, topic="itmo", status=ItemStatus.DONE, day=14, msg_id=None, kind=ItemType.TASK):
    return await env.ctx.items.insert(Item(type=kind, title=title, topic=topic, status=status, start_at=at(day),
                                           all_day=True, source_chat_id=CHAT if msg_id else None,
                                           source_msg_id=msg_id, source_thread_id=20 if msg_id else None))


async def ask(env, question, **kw):
    await assistant.reply(env.ctx, question, chat_id=CHAT, thread_id=BOT, reply_to=1, **kw)
    return env.tg.sent[-1]


def tasks(env):
    return [task for task, _, _ in env.llm.calls]


# --- the index ------------------------------------------------------------------------------------------------

async def test_the_index_follows_writes_and_never_holds_docs(env):
    await note(env, "отпуск на море в августе", 1, thread_id=10, topic="summary")
    # news written to «бот» and filed into it by capture (a note topic: the whole message is kept), as in production
    await capture.record(env.ctx, make_msg("идея: отпуск в Сочи", msg_id=3, thread_id=BOT, topic="bot"), "it", "")
    await env.ctx.messages.upsert(make_msg("паспорт 4510 123456", msg_id=2, thread_id=30, topic="docs"))
    rows = await env.ctx.db.fetchall("SELECT msg_id, topic FROM messages_fts")
    assert [(r["msg_id"], r["topic"]) for r in rows] == [(1, "summary"), (3, "it")]
    await env.ctx.intake.handle_edit(make_msg("отпуск в горах", msg_id=1, thread_id=10, topic="summary",
                                              edited=datetime(2026, 10, 16, 12, 0, tzinfo=MSK)))
    assert [f.text for f in await env.ctx.search.search("гор*", ["summary"])] == ["отпуск в горах"]
    assert await env.ctx.search.search("мор*", ["summary"]) == []
    assert [f.msg_id for f in await env.ctx.search.search("соч*", ["summary", "it"])] == [3]
    await env.ctx.db.execute("UPDATE messages SET topic = 'docs' WHERE msg_id IN (1, 3)")
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM messages_fts") == 0


async def test_the_backfill_indexes_old_rows_once(env):
    await note(env, "лаба 3 по стате сдана", 1, thread_id=20, topic="itmo")
    await env.ctx.db.execute("DELETE FROM messages_fts")
    await env.ctx.db.execute("DELETE FROM schema_migrations WHERE owner = 'core' AND name = '0005_messages_fts'")
    assert await migrate(env.ctx.db, "core", CORE_MIGRATIONS) == ["0005_messages_fts"]
    await env.ctx.db.execute("DELETE FROM schema_migrations WHERE owner = 'core' AND name = '0005_messages_fts'")
    await migrate(env.ctx.db, "core", CORE_MIGRATIONS)
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM messages_fts") == 1


@pytest.mark.parametrize(("raw", "expr"), [
    ("лаб* AND стат*", '("лаб"* AND "стат"*)'),
    ("отпуск* OR мор*", '"отпуск"* OR "мор"*'),
    ('"); DROP TABLE items; --', '("drop" AND "table" AND "items")'),
    ("NEAR(", '"near"'),
    ("* AND", ""),
])
def test_fts_queries_are_only_words(raw, expr):
    assert fts_query(raw) == expr


async def test_search_keeps_to_the_given_topics_and_finds_any_word_when_all_fail(env):
    await note(env, "думаю про отпуск", 1, thread_id=10, topic="summary")
    await note(env, "отпуск с семьёй", 2, thread_id=20, topic="itmo")
    found = await env.ctx.search.search("отпуск* мор*", ["summary", "docs"])
    assert [(f.msg_id, f.topic) for f in found] == [(1, "summary")]


# --- the tools through the assistant ---------------------------------------------------------------------------

async def test_last_is_answered_from_the_plan_with_a_link(env):
    await item(env, "лаба 3 стата", day=14, msg_id=501)
    await item(env, "лаба 2 стата", day=7, msg_id=401)
    await item(env, "паспорт продлить", topic="docs", day=15)
    env.llm.responses["assistant"] = tool("last", "лаб* стат*", "itmo")
    sent = await ask(env, "когда я последний раз сдавал лабу по стате?")
    assert tasks(env) == ["assistant", "history_answer"]
    assert sent.thread_id == BOT
    assert sent.text.startswith("в среду, 14 октября")
    assert '<a href="https://t.me/c/1234567890/20/501">14.10</a>' in sent.text
    asked = env.llm.requests[-1].content
    assert "лаба 3 стата (сделано)" in asked and "лаба 2 стата" in asked and "паспорт" not in asked


async def test_nothing_found_needs_no_second_call(env):
    env.llm.responses["assistant"] = tool("search", "отпуск*")
    sent = await ask(env, "где я писал про отпуск?")
    assert tasks(env) == ["assistant"] and sent.text.startswith("Не нашёл: искал сообщения «отпуск*»")


async def test_search_never_shows_topics_outside_the_list(env):
    await env.ctx.kv.set("history_topics", ["itmo"])
    await note(env, "идея: отпуск в Сочи", 1, thread_id=20, topic="itmo")
    await note(env, "отпуск в Сочи, личное", 2, thread_id=10, topic="summary")
    env.llm.responses["assistant"] = tool("search", "отпуск*")
    sent = await ask(env, "где я писал про отпуск?")
    asked = env.llm.requests[-1].content
    assert "идея: отпуск в Сочи" in asked and "личное" not in asked
    assert "https://t.me/c/1234567890/20/1" in sent.text


async def test_count_lists_the_period(env):
    for day in (2, 6, 9, 13):
        await item(env, "тренировка", topic="gym", status=ItemStatus.ACTIVE, day=day, kind=ItemType.EVENT)
    await item(env, "тренировка", topic="gym", status=ItemStatus.ACTIVE, day=20, kind=ItemType.EVENT)  # not yet
    env.llm.responses["assistant"] = tool("count", "трениров*", "gym", "2026-10-01", "2026-10-31")
    await ask(env, "сколько тренировок в октябре?")
    asked = env.llm.requests[-1].content
    assert "всего 4 за чт, 1 окт – сб, 31 окт" in asked and asked.count("· gym · тренировка") == 4


async def test_timeline_and_status(env):
    await item(env, "дз вычгем", day=12)
    await item(env, "курсач", status=ItemStatus.ACTIVE, day=25, kind=ItemType.DEADLINE)
    env.llm.responses["assistant"] = tool("timeline", "", "", "2026-10-12", "2026-10-12")
    await ask(env, "что было 12 октября?")
    assert "дз вычгем (сделано)" in env.llm.requests[-1].content and "курсач" not in env.llm.requests[-1].content
    env.llm.responses["assistant"] = tool("status", "курсач*")
    await ask(env, "что с курсачом?")
    assert "открыто: 1" in env.llm.requests[-1].content


async def test_the_token_sublimit_leaves_only_links(env):
    await item(env, "лаба 3 стата", day=14, msg_id=501)
    await env.ctx.kv.set("history_daily_tokens", 1000)
    await env.ctx.usage.add_tokens(env.clock.today(), "GigaChat-3-Ultra", 900, 100, task=history.TASK)
    env.llm.responses["assistant"] = tool("last", "лаб* стат*")
    sent = await ask(env, "когда сдавал лабу по стате?")
    assert tasks(env) == ["assistant"]
    assert '<a href="https://t.me/c/1234567890/20/501">' in sent.text and "лимит вопросов" in sent.text


async def test_q_from_itmo_answers_in_the_bot_topic(env):
    from aiogram.types import Chat, Message, Update, User

    from planner.bot.dispatcher import build_dispatcher

    await item(env, "лаба 3 стата", day=14, msg_id=501)
    env.llm.responses["assistant"] = tool("last", "лаб* стат*")
    bot = test_bot()
    msg = Message(message_id=700, date=datetime(2026, 10, 16, 9, 0, tzinfo=MSK),
                  chat=Chat(id=CHAT, type="supergroup", is_forum=True), message_thread_id=20, is_topic_message=True,
                  from_user=User(id=1, is_bot=False, first_name="P"), text="/q когда сдавал лабу по стате?")
    await build_dispatcher(env.ctx).feed_update(bot, Update(update_id=1, message=msg))
    await bot.session.close()
    (sent,) = env.tg.sent
    assert sent.thread_id == BOT and sent.reply_to is None
    assert assistant.HISTORY_HINT in env.llm.calls[0][2]


async def test_an_action_wins_over_a_tool(env):
    env.llm.responses["assistant"] = lambda content: {**NONE, "text": "Предлагаю запомнить", "action": "remember",
                                                      "action_arg": "зал вт и чт", "tool": "last",
                                                      "tool_query": "зал*"}
    sent = await ask(env, "запомни: зал вт и чт")
    assert tasks(env) == ["assistant"] and "Сделать?" in sent.text


# --- validation -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("data", "expected"), [
    ({"tool": "drop"}, None),
    ({"tool": "last"}, None),  # nothing to look for
    ({"tool": "search", "tool_query": "x", "tool_topic": "docs"}, ("search", None)),
    ({"tool": "count", "tool_from": "2026-10-31", "tool_to": "2026-10-01"}, ("count", None)),
    ({"tool": "timeline", "tool_topic": "итмо", "tool_from": "вчера"}, ("timeline", "itmo")),
])
def test_tool_parameters_are_checked(data, expected):
    q = history.from_answer(data, ["summary", "itmo", "gym", "work", "it"])
    assert (q.tool, q.topic) == expected if expected else q is None
    if q is not None and q.tool == "count":
        assert q.start == date(2026, 10, 1) and q.end == date(2026, 10, 31)


def test_history_topics_never_take_docs():
    assert validate_setting("history_topics", "summary, итмо") == ["summary", "itmo"]
    with pytest.raises(ValueError):
        validate_setting("history_topics", "summary,docs")


async def test_a_line_from_the_owners_private_chat_has_no_dead_link(env):
    item = Item(type=ItemType.TASK, title="купить хлеб", status=ItemStatus.ACTIVE, topic="summary",
                source_chat_id=111, source_msg_id=5)
    line = history._item_line(env.ctx, item, datetime(2026, 10, 14, tzinfo=MSK))
    assert line.link is None
    assert "t.me/c" not in history.plain([line], "")
