"""News written to «бот» goes into the plan by itself: the capture fields of
the assistant's own call, the receipt with «Не то», «📌 В план» for maybe, replies to a receipt, the owner's
private chat, guests and asks_capture off."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from planner.features.base import TAKEN, Feature
from planner.llm.base import LLMError
from planner.models import ItemStatus, ItemType
from planner.services import assistant, capture
from planner.services.intake import Recorded
from tests.fakes import BOT_THREAD, CHAT, OWNER, live_env, make_env, make_msg, wired

MSK = ZoneInfo("Europe/Moscow")
FORUM = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")
BOT = 90
REMINDS = 95
GUEST = 555
PLAN_THREADS = (10, 20)  # summary and itmo: the bot never posts there
NONE = {"text": "", "action": "none", "action_arg": "", "tool": "none", "tool_query": "", "tool_topic": "",
        "tool_from": "", "tool_to": "", "capture": "no", "capture_topic": "", "capture_lines": ""}
DZ = {"дз вычгем": {"type": "deadline", "title": "дз вычгем", "date": "2026-11-24"}}


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path), allowed_users=f"{GUEST}, {OWNER}")
    await e.ctx.topics.upsert(BOT, "бот")
    await e.ctx.topics.upsert(REMINDS, "reminds")
    e.ctx.discover[:] = [d for d in e.ctx.discover if not d.repeat]  # no next-step buttons (test_next_step_receipt)
    e.llm.rules = dict(DZ)
    async with wired(e):
        yield e


def says(text="", **fields):
    return lambda content: {**NONE, "text": text, **fields}


def news(topic="itmo", lines="дз вычгем до 24.11", text="", mode="yes"):
    return says(text, capture=mode, capture_topic=topic, capture_lines=lines)


async def send(env, text, *, msg_id, user=OWNER, chat=FORUM, thread=BOT, reply_to=None):
    env.n += 1
    kw = {"message_thread_id": thread, "is_topic_message": True} if thread is not None else {}
    if reply_to is not None:
        kw["reply_to_message"] = Message(message_id=reply_to, date=datetime(2026, 10, 16, 8, 0, tzinfo=timezone.utc),
                                         chat=chat, from_user=User(id=1, is_bot=True, first_name="bot"), text="📌")
    msg = Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc), chat=chat,
                  from_user=User(id=user, is_bot=False, first_name="P"), text=text, **kw)
    await env.dp.feed_update(env.bot, Update(update_id=env.n, message=msg))


async def press(env, sent, action=None):
    data = sent.buttons()[0] if action is None else next(b for b in sent.buttons() if b.endswith(action))
    _, cid, act = data.split(":")
    return await capture.press(env.ctx, int(cid), act, chat_id=sent.chat_id, msg_id=sent.msg_id, html=sent.text)


def asked(env):
    return [task for task, _, _ in env.llm.calls if task == "assistant"]


def no_plan_posts(env):
    return all(s.thread_id not in PLAN_THREADS for s in env.tg.sent)


async def open_items(env, title):
    return [i for i in await env.ctx.items.query(statuses=[ItemStatus.ACTIVE, ItemStatus.PROPOSED])
            if i.title == title]


# --- what gets recorded -------------------------------------------------------------------------------------

async def test_a_question_gets_only_the_answer(env):
    env.llm.responses["assistant"] = says("успеешь, до дедлайна 5 дней")
    await send(env, "успею дз до четверга?", msg_id=201)
    (sent,) = env.tg.sent
    assert sent.text.startswith("успеешь") and sent.buttons() == []
    assert await env.ctx.items.by_source(CHAT, 201) == []


async def test_the_receipt_is_in_the_history_even_with_an_answer(env):
    """The next turn's model sees the receipt («· itmo») as well as its own answer."""
    env.llm.responses["assistant"] = news(text="Принял, задача на выбор.")
    await send(env, "дз вычгем до 24.11, задача на выбор", msg_id=230)
    turns = await env.ctx.turns.recent(CHAT, BOT, env.ctx.clock.now() - assistant.HISTORY_WINDOW, 6)
    assert turns[-1] == ("assistant", "📌 дз вычгем · до вт 24.11 · itmo")


async def test_news_is_recorded_in_its_topic_with_a_receipt_in_bot(env):
    env.llm.responses["assistant"] = news()
    await send(env, "выложили дз по вычгему до 24.11", msg_id=202)
    (item,) = await env.ctx.items.by_source(CHAT, 202)
    assert (item.title, item.topic, item.type, item.status) == ("дз вычгем", "itmo", ItemType.DEADLINE,
                                                                ItemStatus.ACTIVE)
    assert item.source_thread_id == BOT and (202, "👌") in env.tg.reactions
    (receipt,) = env.tg.sent  # the receipt only: the model said nothing, it never says «добавил»
    assert receipt.thread_id == BOT and receipt.reply_to == 202
    assert receipt.text == "📌 дз вычгем · до вт 24.11 · itmo" and receipt.buttons() == ["cap:1:undo"]
    assert no_plan_posts(env) and asked(env) == ["assistant"]
    assert "Запись в план" in env.llm.requests[0].system and "capture" in env.llm.requests[0].schema["properties"]
    stored = await env.ctx.messages.get(CHAT, 202)
    assert stored["topic"] == "itmo" and stored["text"] == "дз вычгем до 24.11"


async def test_news_with_a_question_gets_the_item_the_answer_and_the_receipt(env):
    env.llm.responses["assistant"] = news(text="успеешь: до срока 39 дней")
    await send(env, "выложили дз по вычгему до 24.11, успею?", msg_id=203)
    assert len(await env.ctx.items.by_source(CHAT, 203)) == 1
    answer, receipt = env.tg.sent
    assert answer.text.startswith("успеешь") and answer.buttons() == []
    assert receipt.text.startswith("📌 дз вычгем") and receipt.buttons() == ["cap:1:undo"]
    assert no_plan_posts(env)


async def test_a_note_topic_keeps_the_whole_message_as_the_note(env):
    env.llm.responses["assistant"] = news(topic="it", lines="бот для зала")
    await send(env, "идея: бот для зала с таймером отдыха", msg_id=204)
    (item,) = await env.ctx.items.by_source(CHAT, 204)
    assert (item.type, item.topic, item.title) == (ItemType.NOTE, "it", "идея: бот для зала с таймером отдыха")
    assert env.tg.sent[-1].text == "📝 в it: «идея: бот для зала с таймером отдыха»"
    assert [t for t, _, _ in env.llm.calls] == ["assistant"]  # a note without a date needs no parse call
    assert "бот для зала с таймером" in (await assistant.notes_text(env.ctx) or "")


async def test_a_repeat_in_a_note_topic_is_a_routine_and_the_receipt_says_so(env):
    env.llm.rules = {"стрижк": {"type": "task", "title": "стрижка"}}
    env.llm.responses["assistant"] = news(topic="me", lines="стрижка раз в 2 недели")
    await send(env, "стрижка раз в 2 недели", msg_id=206)
    (item,) = await env.ctx.items.by_source(CHAT, 206)
    assert (item.type, item.topic, item.title) == (ItemType.TASK, "me", "стрижка")
    assert item.meta["rrule"] == "FREQ=WEEKLY;BYDAY=FR;INTERVAL=2"
    assert env.tg.sent[-1].text == "📌 🔁 стрижка · раз в 2 нед.: пт · первый раз пт 30.10 · me"
    timed = item.copy(all_day=False, start_at=datetime(2026, 10, 30, 21, 0, tzinfo=MSK))
    assert capture.line(env.ctx, timed) == "📌 🔁 стрижка · раз в 2 нед.: пт 21:00 · первый раз пт 30.10 · me"
    running = item.copy(start_at=datetime(2026, 9, 4, tzinfo=MSK))  # an old series: no «первый раз»
    assert capture.line(env.ctx, running) == "📌 🔁 стрижка · раз в 2 нед.: пт · me"
    today = item.copy(start_at=datetime.combine(env.ctx.clock.today(), datetime.min.time(), tzinfo=MSK))
    assert " · первый раз сегодня · " in capture.line(env.ctx, today)


async def test_a_dated_deed_in_a_note_topic_takes_the_model_lines_not_the_whole_message(env):
    """A note topic gets the model's lines, not the whole message: with it the title would keep the request words
    («закинь таску …») and a date range would lose its end."""
    env.llm.rules = {"турнир": {"type": "task", "title": "записаться на турнир по шашкам",
                                  "date": "2026-11-05"}}
    lines = "записаться на турнир по шашкам до 5.11"
    env.llm.responses["assistant"] = news(topic="it", lines=lines)
    await send(env, "закинь таску: записаться на турнир по шашкам, запись до 5 ноября", msg_id=205)
    stored = await env.ctx.messages.get(CHAT, 205)
    assert stored["topic"] == "it" and stored["text"] == lines  # today: the whole message
    (item,) = await env.ctx.items.by_source(CHAT, 205)
    assert not item.title.startswith("закинь")


async def test_a_range_in_the_model_lines_of_a_note_topic_keeps_both_dates(env):
    lines = "участвовать в турнире по шашкам с 6 ноября по 8 ноября"
    env.llm.rules = {"турнир": {"type": "task", "title": "участвовать в турнире по шашкам",
                                  "date": "2026-11-06", "end_date": "2026-11-08"}}
    env.llm.responses["assistant"] = news(topic="it", lines=lines)
    await send(env, "поставь таску: участвовать в турнире, с 6 ноября по 8 ноября", msg_id=206)
    (item,) = await env.ctx.items.by_source(CHAT, 206)
    assert item.start_at is not None and item.end_at is not None
    assert item.start_at.date() != item.end_at.date()


async def test_a_long_receipt_shows_five_lines_and_the_rest_as_a_number(env):
    lines = "\n".join(f"дело {n}" for n in range(1, 8))
    env.llm.responses["assistant"] = news(topic="summary", lines=lines)
    await send(env, "на неделе: дела 1–7", msg_id=205)
    assert len(await env.ctx.items.by_source(CHAT, 205)) == 7
    rows = env.tg.sent[-1].text.split("\n")
    assert rows[:5] == [f"📌 дело {n} · summary" for n in range(1, 6)] and rows[5:] == ["и ещё 2"]


async def test_a_line_saved_without_the_model_says_so(env):
    def down(content):
        raise LLMError("parse is down")

    env.llm.responses["parse"] = down  # the line is kept as written, without dates
    env.llm.responses["assistant"] = news()
    await send(env, "выложили дз по вычгему до 24.11", msg_id=206)
    assert env.tg.sent[-1].text == "📌 как есть: «дз вычгем до 24.11» · itmo"


async def test_an_action_or_a_tool_outranks_the_capture(env):
    env.llm.responses["assistant"] = says("Предлагаю запомнить", action="remember", action_arg="зал вт и чт",
                                          capture="yes", capture_topic="gym", capture_lines="зал вт и чт")
    await send(env, "запомни: зал теперь вт и чт", msg_id=207)
    assert await env.ctx.items.by_source(CHAT, 207) == []
    assert env.tg.sent[-1].buttons()[0].startswith("ia:")

    env.llm.responses["assistant"] = says("ищу", tool="search", tool_query="лаб*", capture="yes",
                                          capture_topic="itmo", capture_lines="лаба по стате")
    await send(env, "где я писал про лабу?", msg_id=208)
    assert await env.ctx.items.by_source(CHAT, 208) == []
    assert not any(b.startswith("cap:") for s in env.tg.sent for b in s.buttons())


# --- maybe -----------------------------------------------------------------------------------------------

async def test_maybe_offers_a_button_and_records_only_on_the_press(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить кроссовки", text="кроссовки — дело?",
                                          mode="maybe")
    await send(env, "кроссовки бы новые", msg_id=210)
    (offer,) = env.tg.sent
    assert offer.text == "кроссовки — дело?" and offer.buttons() == ["cap:1:add"]
    assert await env.ctx.items.by_source(CHAT, 210) == []

    assert await press(env, offer) == "Записал"
    (item,) = await env.ctx.items.by_source(CHAT, 210)
    assert item.title == "купить кроссовки" and item.status == ItemStatus.ACTIVE
    assert offer.text == "кроссовки — дело?\n\n📌 купить кроссовки · summary" and offer.buttons() == ["cap:1:undo"]
    assert await capture.press(env.ctx, 1, "add", chat_id=CHAT, msg_id=offer.msg_id, html="") == "Уже записано"
    assert len(await env.ctx.items.by_source(CHAT, 210)) == 1
    assert no_plan_posts(env)


# --- «Не то» and replies to the receipt ------------------------------------------------------------------

async def test_wrong_undoes_the_messages_group(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="дз вычгем до 24.11\nкупить хлеб")
    await send(env, "дз до 24.11 и хлеб", msg_id=220)
    receipt = env.tg.sent[-1]
    assert await press(env, receipt) == "Убрал"
    assert {i.status for i in await env.ctx.items.by_source(CHAT, 220)} == {ItemStatus.DROPPED}
    assert receipt.text == "↩️ убрал"
    assert receipt.buttons() == []
    assert await capture.press(env.ctx, 1, "undo", chat_id=CHAT, msg_id=receipt.msg_id, html="") == "Уже убрал"
    assert (await env.ctx.messages.get(CHAT, 220))["topic"] == "bot"  # not a plan message any more


async def test_a_date_reply_to_a_one_item_receipt_moves_the_item(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить хлеб")
    await send(env, "купить хлеб", msg_id=230)
    receipt = env.tg.sent[-1]
    await send(env, "пн", msg_id=231, reply_to=receipt.msg_id)
    (item,) = await env.ctx.items.by_source(CHAT, 230)
    assert env.ctx.clock.local(item.start_at).date() == date(2026, 10, 19)
    assert receipt.text == "📌 купить хлеб · пн 19.10 · summary"
    assert asked(env) == ["assistant"]  # the reply never reached the model

    await send(env, "отмена", msg_id=232, reply_to=receipt.msg_id)
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DROPPED
    assert receipt.text == "↩️ убрал" and env.tg.sent[-1].text == "↩️ откатил"


async def test_a_reply_to_a_many_item_receipt_gets_a_hint_and_other_text_goes_to_the_model(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить хлеб\nкупить молоко")
    await send(env, "хлеб и молоко", msg_id=240)
    receipt = env.tg.sent[-1]
    await send(env, "пн", msg_id=241, reply_to=receipt.msg_id)
    assert env.tg.sent[-1].text == capture.MANY_HINT
    assert all(i.start_at is None for i in await env.ctx.items.by_source(CHAT, 240))

    env.llm.responses["assistant"] = says("в любой магазин")
    await send(env, "а где купить?", msg_id=242, reply_to=receipt.msg_id)
    assert asked(env) == ["assistant", "assistant"] and env.tg.sent[-1].text == "в любой магазин"


async def _lesson(env, title):
    from planner.models import Item
    start = datetime(2026, 10, 20, 10, 0, tzinfo=MSK)
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title=title, topic="itmo", status=ItemStatus.ACTIVE,
                                    start_at=start, meta={"source": "myitmo:1:2026-10-20"}))


async def test_a_reply_naming_a_subject_sets_it(env):
    """A reply «это по предмету …» under a receipt sets that subject."""
    for title in ("Общее языкознание (лекция)", "Музейное дело (лаба)"):
        await _lesson(env, title)
    env.llm.responses["assistant"] = news(topic="summary", lines="дз 2 до 24.11")
    env.llm.rules = {"дз 2": {"type": "deadline", "title": "дз 2", "date": "2026-11-24", "subject": "IPA/SVO"}}
    await send(env, "дз 2 до 24.11, задача на выбор", msg_id=270)
    receipt = env.tg.sent[-1]
    await send(env, "допиши, что это по предмету яз (общее языкознание)", msg_id=271,
               reply_to=receipt.msg_id)
    (item,) = await env.ctx.items.by_source(CHAT, 270)
    assert (item.subject, item.topic) == ("Общее языкознание", "itmo")  # a subject of his classes is study
    assert asked(env) == ["assistant"] and "Общее языкознание" in env.tg.sent[-1].text


async def test_news_naming_his_subject_is_study(env):
    """«дз 2 по яз» the model put in summary is YAZ's, in itmo, by its abbreviation."""
    for title in ("Общее языкознание (лекция)", "Математическая статистика (практика)"):
        await _lesson(env, title)
    env.llm.responses["assistant"] = news(topic="summary", lines="дз 2 по яз до 24.11")
    await send(env, "дз 2 по яз до 24.11", msg_id=280)
    (item,) = await env.ctx.items.by_source(CHAT, 280)
    assert (item.topic, item.subject) == ("itmo", "Общее языкознание")
    assert env.tg.sent[-1].text.endswith("itmo")


async def test_a_source_s_other_name_names_his_subject_but_moves_nothing_into_itmo(env):
    """«сайт», a source's own name, is История музыки inside itmo; «обновить сайт» in summary stays there."""
    await _lesson(env, "История музыки (лекция)")
    await env.ctx.glossary.upsert_source({"сайт": "История музыки"})
    env.llm.responses["assistant"] = news(topic="summary", lines="обновить сайт 24.11")
    env.llm.rules = {"обновить сайт": {"type": "event", "title": "обновить сайт", "date": "2026-11-24"}}
    await send(env, "обновить сайт 24.11", msg_id=283)
    (item,) = await env.ctx.items.by_source(CHAT, 283)
    assert item.topic == "summary"
    env.llm.responses["assistant"] = news(topic="itmo", lines="лаба сайт до 25.11")
    env.llm.rules = {"лаба сайт": {"type": "deadline", "title": "лаба сайт", "date": "2026-11-25"}}
    await send(env, "лаба сайт до 25.11", msg_id=284)
    (item,) = await env.ctx.items.by_source(CHAT, 284)
    assert (item.topic, item.subject) == ("itmo", "История музыки")


async def _unclear(env, title, msg_id):
    env.llm.responses["assistant"] = news(topic="itmo", lines=f"{title} до 24.11")
    env.llm.rules = {title: {"type": "deadline", "title": title, "date": "2026-11-24"}}
    await send(env, f"{title} до 24.11", msg_id=msg_id)
    receipt = env.tg.sent[-1]
    assert receipt.text.endswith("Какой предмет?")
    return receipt


async def test_a_text_answer_to_the_question_sets_the_subject_of_this_receipt_only(env):
    """«это по …» under the question, read as news is (subjects.guess) — his
    words for a subject too; only the items of this receipt."""
    await _lesson(env, "История музыки (лекция)")
    await _lesson(env, "Общее языкознание (лекция)")
    await env.ctx.kv.set("state:subjects", {"История музыки": ["opera"], "Общее языкознание": ["umlaut"]})
    first = await _unclear(env, "прочитать теорию", 290)
    await _unclear(env, "прочитать статью", 291)
    before = len(asked(env))
    await send(env, "это про opera", msg_id=292, reply_to=first.msg_id)
    (item,) = await env.ctx.items.by_source(CHAT, 290)
    (other,) = await env.ctx.items.by_source(CHAT, 291)
    assert (item.subject, other.subject) == ("История музыки", None)
    assert len(asked(env)) == before  # by code, no model
    assert "История музыки" in env.tg.sent[-1].text


async def test_a_text_answer_it_cannot_read_asks_again_without_the_model(env):
    await _lesson(env, "История музыки (лекция)")
    receipt = await _unclear(env, "прочитать теорию", 293)
    before = len(asked(env))
    await send(env, "это про то самое", msg_id=294, reply_to=receipt.msg_id)
    (item,) = await env.ctx.items.by_source(CHAT, 293)
    assert item.subject is None and len(asked(env)) == before
    assert "Какой предмет?" in env.tg.sent[-1].text


@pytest.mark.parametrize("reply", ["напомни за день", "готово", "сделал", "спасибо", "убери"])
async def test_a_reply_of_another_kind_under_the_question_still_goes_to_the_model(env, reply):
    """Only a reply in a subject's form («это по …», «про …») is asked again; the rest is the
    chat's, as before the question."""
    await _lesson(env, "История музыки (лекция)")
    receipt = await _unclear(env, "прочитать теорию", 295)
    before = len(asked(env))
    env.llm.responses["assistant"] = news(mode="no", text="ок")
    await send(env, reply, msg_id=296, reply_to=receipt.msg_id)
    assert "Не понял предмет" not in env.tg.sent[-1].text
    assert reply == "напомни за день" or len(asked(env)) == before + 1  # «напомни» is the reminders', as before


async def test_no_subject_typed_or_pressed_closes_the_question(env):
    await _lesson(env, "История музыки (лекция)")
    receipt = await _unclear(env, "прочитать теорию", 297)
    await send(env, "без предмета", msg_id=298, reply_to=receipt.msg_id)
    (item,) = await env.ctx.items.by_source(CHAT, 297)
    assert item.subject is None and "Какой предмет?" not in env.tg.sent[-1].text
    second = await _unclear(env, "прочитать статью", 299)
    assert await press(env, second, "s-") == "Без предмета"
    before = len(asked(env))
    env.llm.responses["assistant"] = news(mode="no", text="ок")
    await send(env, "по ней", msg_id=300, reply_to=second.msg_id)  # the question is answered: the chat's
    assert len(asked(env)) == before + 1


async def test_the_receipt_says_the_subject_by_his_abbreviation(env):
    """«📌 яз · дз 2 · до вт 24.11 · itmo»; a title that says it already is not doubled."""
    await _lesson(env, "Общее языкознание (лекция)")
    await env.ctx.kv.set("state:subjects", {"Общее языкознание": ["umlaut", "ablaut"]})
    env.llm.responses["assistant"] = news(topic="itmo", lines="дз 2 до 24.11\nдз по яз до 25.11")
    env.llm.rules = {"дз 2": {"type": "deadline", "title": "дз 2", "date": "2026-11-24"},
                     "дз по яз": {"type": "deadline", "title": "дз по яз", "date": "2026-11-25"}}
    await send(env, "дз 2 до 24.11, задача на выбор\nдз по яз до 25.11", msg_id=282)
    assert env.tg.sent[-1].text.splitlines() == ["📌 яз · дз 2 · до вт 24.11 · itmo",
                                                 "📌 дз по яз · до ср 25.11 · itmo"]


async def test_a_word_of_a_subject_keeps_news_in_its_topic(env):
    """A subject's words («docker») tell it inside itmo, they never take work out of work."""
    python = "Практикум по программированию на языке Python"
    await _lesson(env, f"{python} (лекция)")
    await env.ctx.kv.set("state:subjects", {python: ["генераторы", "декораторы"]})
    env.llm.responses["assistant"] = news(topic="work", lines="поднять docker на стенде до 24.11")
    await send(env, "поднять docker на стенде до 24.11", msg_id=281)
    (item,) = await env.ctx.items.by_source(CHAT, 281)
    assert (item.topic, item.subject) == ("work", None)


async def test_a_reply_naming_no_subject_still_goes_to_the_model(env):
    await _lesson(env, "Общее языкознание (лекция)")
    env.llm.responses["assistant"] = news()
    await send(env, "дз вычгем до 24.11", msg_id=272)
    receipt = env.tg.sent[-1]
    env.llm.responses["assistant"] = says("ок")
    await send(env, "а это сложное?", msg_id=273, reply_to=receipt.msg_id)
    assert asked(env) == ["assistant", "assistant"]


async def test_a_move_to_the_topic_it_is_in_says_so(env):
    """«в itmo» on an itmo item must not redraw the same receipt as if something had changed."""
    env.llm.responses["assistant"] = news()
    await send(env, "дз вычгем до 24.11", msg_id=274)
    receipt = env.tg.sent[-1]
    await send(env, "в itmo", msg_id=275, reply_to=receipt.msg_id)
    assert env.tg.sent[-1].text.startswith("Уже в itmo")
    (item,) = await env.ctx.items.by_source(CHAT, 274)
    rows = await env.ctx.db.fetchall("SELECT action FROM journal WHERE item_id = ?", (item.id,))
    assert [r["action"] for r in rows] == ["create"]


async def test_this_in_the_chat_is_the_item_of_the_last_receipt(env):
    """«добавь туда» after a receipt: the model's paraphrase may match nothing in the plan."""
    env.llm.responses["assistant"] = news(topic="summary", lines="дз вычгем до 24.11")
    await send(env, "дз вычгем до 24.11", msg_id=276)
    env.llm.responses["assistant"] = says("Предлагаю перенести.", action="move",
                                          action_arg="itmo: вторая работа")
    await send(env, "нет, это учёба, добавь туда", msg_id=277)
    assert env.tg.sent[-1].text.startswith("<b>Перенести?</b> дз вычгем") and env.tg.sent[-1].buttons()


# --- twins -------------------------------------------------------------------------------------------------

async def test_the_same_line_pinned_later_in_summary_is_one_item(env):
    env.llm.responses["assistant"] = news()
    await send(env, "выложили дз по вычгему до 24.11", msg_id=250)
    await env.ctx.intake.handle_message(make_msg("дз вычгем до 24.11", msg_id=251))
    (item,) = await open_items(env, "дз вычгем")
    assert item.source_msg_id == 251  # the pinned line took it over: its later edits update it


async def test_news_already_in_the_plan_stays_where_it_is(env):
    await env.ctx.intake.handle_message(make_msg("дз вычгем до 24.11", msg_id=260))
    env.llm.responses["assistant"] = news()
    await send(env, "кстати дз по вычгему до 24.11", msg_id=261)
    (item,) = await open_items(env, "дз вычгем")
    assert item.source_msg_id == 260
    assert env.tg.sent[-1].text == "☑️ уже в плане: «дз вычгем»" and env.tg.sent[-1].buttons() == []


async def test_an_edited_chat_line_never_takes_a_line_of_the_pin(env):
    await env.ctx.intake.handle_message(make_msg("купить молоко", msg_id=251))
    (milk,) = await open_items(env, "купить молоко")
    env.llm.responses["assistant"] = news(topic="summary", lines="дз вычгем до 24.11")
    await send(env, "дз по вычгему до 24.11", msg_id=300)
    receipt = env.tg.sent[-1]
    env.llm.rules = {"купить молоко": [{"title": "дз вычгем"}, {"title": "купить молоко"}], **DZ}
    env.llm.responses["assistant"] = news(topic="summary", lines="дз вычгем до 24.11 и купить молоко")
    env.n += 1
    edited = Message(message_id=300, date=datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc), chat=FORUM,
                     from_user=User(id=OWNER, is_bot=False, first_name="P"),
                     text="дз по вычгему до 24.11 и купить молоко", message_thread_id=BOT, is_topic_message=True,
                     edit_date=int(datetime(2026, 10, 16, 9, 5, tzinfo=timezone.utc).timestamp()))
    await env.dp.feed_update(env.bot, Update(update_id=env.n, edited_message=edited))
    assert (await env.ctx.items.get(milk.id)).source_msg_id == 251  # it stays in the pin
    assert await press(env, receipt) == "Убрал"
    assert (await env.ctx.items.get(milk.id)).status == ItemStatus.ACTIVE  # «Не то» never drops the pin's line


# --- who and where -----------------------------------------------------------------------------------------

async def test_the_owners_private_chat_records_like_bot_and_twins_with_the_group(env):
    env.llm.responses["assistant"] = news()
    await send(env, "выложили дз по вычгему до 24.11", msg_id=270, chat=Chat(id=OWNER, type="private"), thread=None)
    (item,) = await env.ctx.items.by_source(OWNER, 270)
    assert item.topic == "itmo" and env.tg.sent[-1].chat_id == OWNER and env.tg.sent[-1].thread_id is None
    await env.ctx.intake.handle_message(make_msg("дз вычгем до 24.11", msg_id=271))
    assert len(await open_items(env, "дз вычгем")) == 1


@pytest.mark.nonprod(plan_source="pin")
async def test_capture_off_is_the_old_chat(env):
    await env.ctx.kv.set("asks_capture", False)
    env.llm.responses["assistant"] = news(text="ок, строка: <code>дз вычгем до 24.11</code>")
    await send(env, "выложили дз по вычгему до 24.11", msg_id=290)
    assert await env.ctx.items.query() == []
    request = env.llm.requests[0]
    assert "capture" not in request.schema["properties"] and request.system.startswith(assistant.ROLE)
    assert "Запись в план" not in request.system and "<code>дз вычгем до 24.11</code>" in request.system
    (sent,) = env.tg.sent
    assert sent.buttons() == [] and "дз вычгем" in sent.text


def test_the_capture_role_drops_the_line_to_copy_and_keeps_no_fake_promises():
    assert "<code>дз вычгем до 24.11</code>" in assistant.ROLE
    assert "<code>дз вычгем" not in assistant.ROLE_CAPTURE and "заполни capture" in assistant.ROLE_CAPTURE
    assert "добавить или" not in assistant.ROLE_CAPTURE and "добавил в план" in assistant.ROLE_CAPTURE
    assert "никогда не пишешь «добавил»" in capture.prompt_part()


async def test_a_message_in_reminds_is_neither_stored_nor_parsed(env):
    await send(env, "посмотреть доклад про RAG", msg_id=295, thread=REMINDS)
    assert await env.ctx.messages.get(CHAT, 295) is None
    assert env.llm.calls == [] and env.tg.sent == [] and await env.ctx.items.query() == []


async def test_a_short_voice_in_bot_takes_the_same_path(db, clock, tmp_path):
    from planner.features.media import MediaFeature
    from planner.features.media.files import FileRef
    from tests.test_feat_media import FakeTranscriber

    feature = MediaFeature(transcriber=FakeTranscriber("выложили дз по вычгему до 24.11"))
    e = await make_env(db, clock, features=[feature], data_dir=str(tmp_path))
    await e.ctx.topics.upsert(BOT, "бот")
    e.llm.rules = dict(DZ)
    e.llm.responses["assistant"] = news()
    e.tg.files["v"] = b"ogg"
    await feature.handle(e.ctx, make_msg("", msg_id=296, thread_id=BOT, topic="bot", kind="voice"),
                         FileRef("v", "voice", 1_000, duration=5))
    (item,) = await e.ctx.items.by_source(CHAT, 296)
    assert item.topic == "itmo" and e.tg.sent[-1].text.startswith("📌 дз вычгем")


def test_the_models_capture_is_normalized():
    assert capture.from_answer({"capture": "no", "capture_topic": "itmo", "capture_lines": "x"}) is None
    assert capture.from_answer({"capture": "yes", "capture_topic": "itmo", "capture_lines": "  "}) is None
    got = capture.from_answer({"capture": "YES", "capture_topic": "docs", "capture_lines": " a  b \n\n c "})
    assert got == capture.Wanted("yes", "summary", "a b\nc")  # docs is never a capture topic
    assert capture.from_answer({"capture": "maybe", "capture_topic": "итмо", "capture_lines": "x"}).topic == "itmo"
    assert capture.caption_topic("скан в итмо") == "itmo" and capture.caption_topic("просто фото") is None


# --- the buttons through the production dispatcher: answered before the slow work ------------------------

@pytest.fixture
async def live(db, clock):
    """The prod wiring (real Bot on a recording session, the production dispatcher): what Telegram would get."""
    e = await live_env(db, clock)
    e.session.responses["EditMessageText"] = True  # the recording session has no default for Message | bool
    e.n = 0
    yield e
    await e.bot.session.close()


def chat_msg(text, msg_id):
    return make_msg(text, msg_id, thread_id=BOT_THREAD, topic="bot")


async def tap(live, data, *, message_id, text="📌"):
    """A callback Update for a button under message `message_id` in the «бот» topic, through the dispatcher."""
    live.n += 1
    shown = Message(message_id=message_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc), chat=FORUM,
                    from_user=User(id=1, is_bot=True, first_name="bot"), text=text,
                    message_thread_id=BOT_THREAD, is_topic_message=True)
    query = CallbackQuery(id=str(live.n), from_user=User(id=OWNER, is_bot=False, first_name="P"), chat_instance="c",
                          message=shown, data=data)
    await live.dp.feed_update(live.bot, Update(update_id=live.n, callback_query=query))


def answers_when_work_starts(live, monkeypatch) -> list[int]:
    """How many callback answers had reached Telegram each time the slow work (capture.press) started."""
    seen: list[int] = []
    real = capture.press

    async def spy(*args, **kwargs):
        seen.append(len(live.session.named("AnswerCallbackQuery")))
        return await real(*args, **kwargs)

    monkeypatch.setattr(capture, "press", spy)
    return seen


async def test_in_plan_answers_the_button_before_recording_then_edits(live, monkeypatch):
    offer_id = await capture.offer(live.ctx, chat_msg("кроссовки бы новые", 240),
                                   capture.Wanted("maybe", "summary", "купить кроссовки"), "кроссовки — дело?")
    seen = answers_when_work_starts(live, monkeypatch)
    await tap(live, "cap:1:add", message_id=offer_id, text="кроссовки — дело?")
    assert seen == [1]  # Telegram rejects a late answer: the toast goes out before the parse and CalDAV
    order = [type(m) for m in live.session.calls if isinstance(m, (AnswerCallbackQuery, EditMessageText))]
    assert order == [AnswerCallbackQuery, EditMessageText]
    (toast,) = live.session.named("AnswerCallbackQuery")
    assert toast.text == "Записываю…"
    (item,) = await live.ctx.items.by_source(CHAT, 240)
    assert item.title == "купить кроссовки"


async def test_not_this_answers_first_and_a_second_tap_is_a_toast_only(live, monkeypatch):
    src = chat_msg("купить хлеб", 241)
    rec = await capture.record(live.ctx, src, "summary", "купить хлеб")
    receipt_id = await capture.send_receipt(live.ctx, src, rec, topic="summary", lines="купить хлеб")
    seen = answers_when_work_starts(live, monkeypatch)
    await tap(live, "cap:1:undo", message_id=receipt_id)
    await tap(live, "cap:1:undo", message_id=receipt_id)
    assert seen == [1]  # the second tap does no work and edits nothing
    assert [t.text for t in live.session.named("AnswerCallbackQuery")] == [None, "Уже убрал"]
    (edit,) = live.session.named("EditMessageText")
    assert edit.text == capture.UNDONE
    assert {i.status for i in await live.ctx.items.by_source(CHAT, 241)} == {ItemStatus.DROPPED}


async def test_a_tap_on_a_missing_capture_is_a_stale_toast_only(live, monkeypatch):
    seen = answers_when_work_starts(live, monkeypatch)
    await tap(live, "cap:99:undo", message_id=7001)
    assert seen == []
    (toast,) = live.session.named("AnswerCallbackQuery")
    assert toast.text == "Устарело" and live.session.named("EditMessageText") == []


async def test_in_plan_with_nothing_to_record_says_so_in_the_message(live, monkeypatch):
    offer_id = await capture.offer(live.ctx, chat_msg("что-то", 242), capture.Wanted("maybe", "summary", "x"), "дело?")

    async def nothing(*_args, **_kwargs):
        return Recorded()

    monkeypatch.setattr(capture, "record", nothing)
    await tap(live, "cap:1:add", message_id=offer_id, text="дело?")
    (toast,) = live.session.named("AnswerCallbackQuery")
    assert toast.text == "Записываю…"  # answered before the work: the outcome has to be in the message itself
    (edit,) = live.session.named("EditMessageText")
    assert edit.text == f"дело?\n\n{capture.NOTHING}" and edit.reply_markup is None


# --- edge cases ------------------------------------------------------------------------------------------

class _TakesTheLines(Feature):
    """Takes the model's lines in the intake, never the owner's text (the chat's pre_intake sees that first)."""

    name = "takes_the_lines"

    async def pre_intake(self, ctx, msg):
        return TAKEN if msg.text.startswith("взять") else None


async def test_a_message_the_intake_consumed_gets_no_nothing_recorded(env):
    env.ctx.features.append(_TakesTheLines())
    env.llm.responses["assistant"] = news(topic="itmo", lines="взять это")
    await send(env, "хочу вот это", msg_id=300)
    assert await env.ctx.items.by_source(CHAT, 300) == []
    assert all(s.text != assistant.NOTHING_RECORDED for s in env.tg.sent)


async def test_glossary_shaped_lines_from_the_chat_are_no_glossary(env):
    """The lines the chat files in itmo are the model's answer to any text (a forward, a groupmate's
    news), never his glossary message: that is only his own message in itmo (or /glossary).
    Pinned as it is now, a known gap: his own glossary pasted into «бот» is two undated itmo deeds with
    the usual receipt and «Не то», not a word about the glossary. A change here is a decision, not a fix."""
    before = await env.ctx.glossary.all()
    env.llm.responses["assistant"] = news(topic="itmo", lines="лр = лабораторная работа\nдз = домашнее задание")
    await send(env, "лр = лабораторная работа, дз = домашнее задание", msg_id=300)
    assert await env.ctx.glossary.all() == before and await env.ctx.kv.get("glossary_msg_id") is None
    assert not any("Словарь" in s.text for s in env.tg.sent)
    deeds = await env.ctx.items.by_source(CHAT, 300)
    assert sorted(i.title for i in deeds) == ["дз = домашнее задание", "лр = лабораторная работа"]
    assert all(i.type == ItemType.TASK and i.status == ItemStatus.ACTIVE and i.topic == "itmo"
               and i.start_at is None for i in deeds)
    (receipt,) = env.tg.sent
    assert receipt.thread_id == BOT and receipt.buttons() == ["cap:1:undo"]
    assert receipt.text == "📌 лр = лабораторная работа · itmo\n📌 дз = домашнее задание · itmo"


def test_a_caption_names_a_topic_only_explicitly():
    assert capture.caption_topic("лабораторная работа до 5.11") is None
    assert capture.caption_topic("look at it") is None and capture.caption_topic("me too") is None
    assert capture.caption_topic("скан в итмо") == "itmo" and capture.caption_topic("#gym план") == "gym"
    assert capture.caption_topic("итмо") == "itmo" and capture.caption_topic("Зал.") == "gym"


async def test_a_deleted_receipt_does_not_break_the_undo(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить хлеб")
    await send(env, "купить хлеб", msg_id=301)
    gone = env.tg.sent[-1].msg_id
    del env.tg.messages[gone]  # the owner deleted the receipt: the fake's edit raises KeyError, a LookupError
    assert await capture.press(env.ctx, 1, "undo", chat_id=CHAT, msg_id=gone, html="") == "Убрал"
    assert {i.status for i in await env.ctx.items.by_source(CHAT, 301)} == {ItemStatus.DROPPED}


@pytest.mark.nonprod(plan_source="pin")
async def test_wrong_keeps_an_item_the_pinned_line_took_over(env):
    env.llm.responses["assistant"] = news()
    await send(env, "выложили дз по вычгему до 24.11", msg_id=302)
    receipt = env.tg.sent[-1]
    before = receipt.text
    await env.ctx.intake.handle_message(make_msg("дз вычгем до 24.11", msg_id=303))
    assert await press(env, receipt) == "Уже в закрепе — не трогаю"
    assert receipt.text == before and len(await open_items(env, "дз вычгем")) == 1


async def test_the_models_lines_ignore_the_strikes_of_the_original(env):
    src = make_msg("что-то купить хлеб", msg_id=304, thread_id=BOT, topic="bot", struck=[(0, 18)])
    rec = await capture.record(env.ctx, src, "summary", "купить хлеб")
    assert [i.title for i in rec.created] == ["купить хлеб"]


async def test_a_date_reply_keeps_the_already_planned_lines(env):
    await env.ctx.intake.handle_message(make_msg("дз вычгем до 24.11", msg_id=305))
    env.llm.responses["assistant"] = news(topic="summary", lines="дз вычгем до 24.11\nкупить хлеб")
    await send(env, "дз и хлеб", msg_id=306)
    receipt = env.tg.sent[-1]
    await send(env, "пн", msg_id=307, reply_to=receipt.msg_id)
    assert receipt.text == "📌 купить хлеб · пн 19.10 · summary\n☑️ уже в плане: «дз вычгем»"


@pytest.mark.nonprod(plan_source="pin")
async def test_not_this_on_a_line_the_pin_took_over_says_so_in_the_toast(live):
    src = chat_msg("купить хлеб", 243)
    rec = await capture.record(live.ctx, src, "summary", "купить хлеб")
    receipt_id = await capture.send_receipt(live.ctx, src, rec, topic="summary", lines="купить хлеб")
    await live.ctx.intake.handle_message(make_msg("купить хлеб", msg_id=244))  # the pin takes the line over
    await tap(live, "cap:1:undo", message_id=receipt_id)
    (toast,) = live.session.named("AnswerCallbackQuery")
    assert toast.text == capture.KEPT_TOAST and live.session.named("EditMessageText") == []


async def usage(env):
    return [(r["kind"], r["key"]) for r in await env.ctx.db.fetchall("SELECT kind, key FROM usage_events ORDER BY id")]


async def test_usage_news_recorded_wrong_and_a_reply_are_noted(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить хлеб")
    await send(env, "купить хлеб", msg_id=250)
    # a message to «бот» that reaches the model is noted by what came of it: news is assistant:capture
    assert await usage(env) == [("assistant", "capture"), ("capture", "recorded")]
    receipt = env.tg.sent[-1]
    await send(env, "пн", msg_id=251, reply_to=receipt.msg_id)
    assert (await usage(env))[2:] == [("capture", "reply")]
    assert await press(env, receipt) == "Убрал"
    assert (await usage(env))[-1] == ("capture", "wrong")


async def test_usage_a_cancel_reply_counts_as_wrong_and_a_question_as_a_question(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить хлеб")
    await send(env, "купить хлеб", msg_id=260)
    receipt = env.tg.sent[-1]
    await send(env, "отмена", msg_id=261, reply_to=receipt.msg_id)
    env.llm.responses["assistant"] = says("ответ")
    await send(env, "что у меня завтра?", msg_id=262)
    assert (await usage(env))[2:] == [("capture", "wrong"), ("assistant", "question")]


async def test_usage_a_proposal_is_an_action_not_a_question(env):
    env.llm.responses["assistant"] = says("ок", action="remember", action_arg="люблю чай")
    await send(env, "запомни, что я люблю чай", msg_id=263)
    assert await usage(env) == [("assistant", "action")]


async def test_a_button_under_another_message_than_its_receipt_is_stale(env):
    """Ids start at 1 again in a fresh base (a guest after /forget): «Не то» under an old receipt never takes back
    what a new capture with the same id recorded."""
    env.llm.responses["assistant"] = news(topic="summary", lines="купить хлеб")
    await send(env, "купить хлеб", msg_id=270)
    receipt = env.tg.sent[-1]
    (cid,) = [int(b.split(":")[1]) for b in receipt.buttons()]
    assert await capture.blocked(env.ctx, cid, "undo", msg_id=receipt.msg_id + 50) == "Устарело"
    assert await capture.press(env.ctx, cid, "undo", chat_id=receipt.chat_id, msg_id=receipt.msg_id + 50,
                               html="старая") == "Устарело"
    (item,) = await env.ctx.items.by_source(CHAT, 270)
    assert item.is_open


async def test_a_press_before_the_receipt_id_is_saved_still_acts(env):
    """The button is out a moment before bot_msg_id is written: a quick «Не то» then is not «Устарело»."""
    env.llm.responses["assistant"] = news(topic="summary", lines="купить хлеб")
    await send(env, "купить хлеб", msg_id=271)
    receipt = env.tg.sent[-1]
    (cid,) = [int(b.split(":")[1]) for b in receipt.buttons()]
    await env.ctx.db.execute("UPDATE captures SET bot_msg_id = NULL WHERE id = ?", (cid,))
    assert await capture.blocked(env.ctx, cid, "undo", msg_id=receipt.msg_id) is None
    assert await press(env, receipt) == "Убрал"


async def test_a_maybe_on_a_plain_deed_for_today_is_written_with_its_receipt(env):
    """«щас позвонить маме»: the model often says «maybe»; the deed is written, «Не то» takes it back."""
    env.llm.responses["assistant"] = news(topic="summary", lines="позвонить маме сегодня", mode="maybe")
    await send(env, "щас позвонить маме", msg_id=211)
    (item,) = await env.ctx.items.by_source(CHAT, 211)
    assert item.title.startswith("позвонить маме") and item.status == ItemStatus.ACTIVE
    receipt = env.tg.sent[-1]
    assert not any(b.endswith(":add") for b in receipt.buttons()) and receipt.text != "Похоже на дело. Записать в план?"


async def test_a_maybe_on_a_question_for_today_still_asks(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="позвонить маме", text="позвонить — дело?",
                                          mode="maybe")
    await send(env, "щас позвонить маме?", msg_id=212)
    assert await env.ctx.items.by_source(CHAT, 212) == []
    assert env.tg.sent[-1].buttons() == ["cap:1:add"]
