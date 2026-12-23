"""The next-step button: under the model's answer one
button whose press answers with a command's output — «📅 Пары недели» (/pairs), «📌 Все сроки» (/dd), «🔎 Искать в
истории» (/q). Chosen by code (no model call), on the engine of the other
next-step buttons: fading, five a day, `hints` off → none."""

from datetime import UTC, datetime, time, timedelta

import pytest
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from planner.features.study.snapshot import refresh
from planner.features.study import StudyFeature
from planner.models import Item, ItemStatus, ItemType
from planner.services import hints
from tests.fakes import StudyHost, make_env
from tests.test_capture import says
from tests.test_study import lesson
from tests.test_hints_by_occasion import owner  # noqa: F401 - the fixture
from tests.test_tenants import UID, OWNER, dm, feed, live_pair


@pytest.fixture
async def pair(db, clock, tmp_path):
    study = StudyFeature()
    e = await live_pair(db, clock, tmp_path, owner_features=[StudyHost(), study], tenant_features=[study])
    e.t.discover[:] = [d for d in e.t.discover if not d.first_day]  # his first day is behind him
    await lesson(e.ctx, "статистика")
    await lesson(e.ctx, "физра", start=time(13, 30), end=time(15, 0))
    await refresh(e.ctx)
    yield e
    await e.t.db.close()
    await e.bot.session.close()


def last(e):
    return e.session.sends()[-1]


def datas(m) -> list[str]:
    return [b.callback_data for row in (m.reply_markup.inline_keyboard if m.reply_markup else []) for b in row]


def labels(m) -> list[str]:
    return [b.text for row in (m.reply_markup.inline_keyboard if m.reply_markup else []) for b in row]


async def tap(e, sent, data, user=UID, chat=UID):
    e.n += 1
    shown = Message(message_id=900 + e.n, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC),
                    chat=Chat(id=chat, type="private"), from_user=User(id=1, is_bot=True, first_name="bot"),
                    text=sent.text, reply_markup=sent.reply_markup)
    query = CallbackQuery(id=str(e.n), from_user=User(id=user, is_bot=False, first_name="B"), chat_instance="c",
                          message=shown, data=data)
    await e.dp.feed_update(e.bot, Update(update_id=e.n, callback_query=query))


def toast(e) -> str | None:
    return [m for m in e.session.calls if type(m).__name__ == "AnswerCallbackQuery"][-1].text


async def ask(e, text: str, n: int = 1):
    await feed(e, dm(UID, text, n))
    return last(e)


async def test_a_guest_with_the_layer_asks_about_a_class_and_the_press_gives_pairs(pair):
    await pair.t.kv.set("study_group", True)
    pair.t.llm.responses["assistant"] = says("Завтра статистики нет.")
    calls = len(pair.t.llm.calls)
    answer = await ask(pair, "когда завтра стата?")
    assert "статистики нет" in answer.text and labels(answer) == [hints.PAIRS_WEEK]
    assert len(pair.t.llm.calls) == calls + 1  # the answer only: the button is code's
    await tap(pair, answer, datas(answer)[0])
    said = last(pair)
    assert said is not answer and "статистика" in said.text and "физра" in said.text
    assert said.chat_id == UID
    assert len(pair.t.llm.calls) == calls + 1  # the press asks no model either
    assert await pair.t.kv.get("state:offer:pairs") == {"misses": 0, "quiet": None}


async def test_a_guest_without_the_layer_gets_no_pairs_button(pair):
    pair.t.llm.responses["assistant"] = says("Не знаю.")
    assert hints.PAIRS_WEEK not in labels(await ask(pair, "когда завтра стата?"))


async def test_a_question_about_deadlines_gets_all_deadlines(pair):
    pair.t.llm.responses["assistant"] = says("Сроков немного.")
    answer = await ask(pair, "какие дедлайны на неделе?")
    assert labels(answer) == [hints.ALL_DEADLINES]
    await tap(pair, answer, datas(answer)[0])
    assert last(pair) is not answer and last(pair).chat_id == UID  # /dd's own words


async def test_a_plain_question_gets_no_command_button(pair):
    await pair.t.kv.set("study_group", True)
    pair.t.llm.responses["assistant"] = says("Привет.")
    assert labels(await ask(pair, "как дела?")) == []


async def test_hints_off_no_button_and_an_old_press_is_stale(pair):
    await pair.t.kv.set("study_group", True)
    pair.t.llm.responses["assistant"] = says("Завтра статистики нет.")
    answer = await ask(pair, "когда завтра стата?")
    await pair.t.kv.set("hints", False)
    assert labels(await ask(pair, "когда завтра стата?", 2)) == []
    sent = len(pair.session.sends())
    await tap(pair, answer, datas(answer)[0])
    assert len(pair.session.sends()) == sent and toast(pair) == "Устарело"


async def test_a_press_after_the_layer_is_off_is_stale(pair):
    await pair.t.kv.set("study_group", True)
    pair.t.llm.responses["assistant"] = says("Завтра статистики нет.")
    answer = await ask(pair, "когда завтра стата?")
    await pair.t.kv.set("study_group", False)
    sent = len(pair.session.sends())
    await tap(pair, answer, datas(answer)[0])
    assert len(pair.session.sends()) == sent and toast(pair) == "Устарело"


async def test_his_button_pressed_in_the_owner_s_chat_leaks_nothing(pair):
    await pair.t.kv.set("study_group", True)
    pair.t.llm.responses["assistant"] = says("Сроков немного.")
    answer = await ask(pair, "какие дедлайны на неделе?")
    sent = len(pair.session.sends())
    await tap(pair, answer, datas(answer)[0], user=OWNER, chat=OWNER)  # the owner's base has no such message
    assert all(m.chat_id != UID for m in pair.session.sends()[sent:])


async def test_three_unpressed_fade_it(pair):
    await pair.t.kv.set("study_group", True)
    pair.t.llm.responses["assistant"] = says("Завтра статистики нет.")
    for n in range(4):
        assert (labels(await ask(pair, "когда завтра стата?", n + 1)) == [hints.PAIRS_WEEK]) == (n < 3)


# --- the owner's history question ---

async def test_the_history_question_gets_the_history_button(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.discover[:] = [d for d in e.ctx.discover if d.repeat]
    await e.ctx.kv.set("history_tools", True)
    question = "когда я последний раз был в зале?"
    got = (await hints.hint(e.ctx, "answer", hints.Occasion(question)))[1]
    assert got is not None and got.text == hints.SEARCH_HISTORY and got.callback_data == "oc:q"
    assert (await hints.hint(e.ctx, "answer", hints.Occasion("что завтра?")))[1] is None
    await e.ctx.kv.set("history_tools", False)
    assert (await hints.hint(e.ctx, "answer", hints.Occasion(question)))[1] is None


async def test_the_owner_presses_search_history_and_it_asks_with_the_tool(owner):  # noqa: F811 - the fixture
    from tests.test_capture import BOT, FORUM, send

    owner.ctx.discover[:] = [d for d in owner.ctx.discover if d.repeat]
    await owner.ctx.kv.set("history_tools", True)
    owner.llm.responses["assistant"] = says("Не помню.")
    question = "когда я последний раз был в зале?"
    await send(owner, question, msg_id=501)
    answer = owner.tg.sent[-1]
    assert [b.text for row in answer.kb.inline_keyboard for b in row] == [hints.SEARCH_HISTORY]
    asked = len(owner.llm.calls)
    owner.n += 1
    his = Message(message_id=501, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=FORUM,
                  from_user=User(id=OWNER, is_bot=False, first_name="P"), text=question, message_thread_id=BOT,
                  is_topic_message=True)
    shown = Message(message_id=answer.msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=FORUM,
                    from_user=User(id=1, is_bot=True, first_name="bot"), text="Не помню.", reply_markup=answer.kb,
                    message_thread_id=BOT, is_topic_message=True, reply_to_message=his)
    for n, user in enumerate((UID, OWNER)):  # someone else's press first: stale, nothing asked
        query = CallbackQuery(id=f"q{n}", from_user=User(id=user, is_bot=False, first_name="P"), chat_instance="c",
                              message=shown, data="oc:q")
        await owner.dp.feed_update(owner.bot, Update(update_id=owner.n + n, callback_query=query))
        if user == UID:
            assert len(owner.llm.calls) == asked
    assert len(owner.llm.calls) == asked + 1 and "последний раз" in str(owner.llm.calls[-1][2])
    assert owner.tg.sent[-1] is not answer
    assert await owner.ctx.kv.get(hints.HISTORY_KEY) == {"misses": 0, "quiet": None}


# --- the owner's presses: runs_instance, lessons=None ---

@pytest.fixture
async def own(db, clock, tmp_path):
    from tests.fakes import wired
    from tests.test_capture import BOT
    from tests.tg_session import RecordingSession

    e = await make_env(db, clock, data_dir=str(tmp_path), features=[StudyFeature()])
    await e.ctx.topics.upsert(BOT, "бот")
    async with wired(e):
        await e.bot.session.close()
        e.bot.session = RecordingSession()
        yield e


def replies(e) -> list[str]:
    return [m.text for m in e.bot.session.calls if type(m).__name__ == "SendMessage"]


@pytest.mark.parametrize(("data", "command"), [("oc:pairs", "/pairs неделя"), ("oc:dd", "/dd")])
async def test_the_owner_presses_a_command_button_and_gets_his_own_command_output(own, data, command):
    from tests.test_capture import send
    from tests.test_hints_by_occasion import tap

    own.ctx.discover[:] = [d for d in own.ctx.discover if d.repeat]
    await own.ctx.kv.set("hints", True)
    await lesson(own.ctx, "статистика")
    await own.ctx.items.insert(Item(type=ItemType.DEADLINE, title="отчёт по физике", topic="summary",
                                    status=ItemStatus.ACTIVE, start_at=own.clock.now() + timedelta(days=3)))
    await send(own, command, msg_id=601)
    typed = replies(own)
    assert typed and ("статистика" in typed[-1] or "отчёт по физике" in typed[-1])
    await tap(own, type("Shown", (), {"msg_id": 9, "kb": None})(), data)
    assert len(replies(own)) == len(typed) + 1 and replies(own)[-1] == typed[-1]


async def test_an_answer_that_drops_the_button_spends_no_miss_and_no_slot(pair, monkeypatch):
    from planner.services import chat_actions

    async def instead(ctx, proposed, question):
        return chat_actions.Prepared("Не нашёл такого дела.")  # prep.text: the model's words are replaced

    monkeypatch.setattr(chat_actions, "prepare", instead)
    await pair.t.kv.set("study_group", True)
    pair.t.llm.responses["assistant"] = says("Сроков немного.")
    answer = await ask(pair, "какие дедлайны на неделе?")
    assert datas(answer) == [] and "Не нашёл" in answer.text  # the button never showed
    assert (await pair.t.kv.get(hints.OFFER_DAY) or ["", 0])[1] == 0
    assert not (await pair.t.kv.get("state:offer:dd") or {}).get("misses")
