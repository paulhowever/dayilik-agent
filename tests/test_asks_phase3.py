"""«сделал X» closes an item after «Да», an edit of a recorded message
updates its items."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from aiogram.types import Message, Update, User

from planner.models import Item, ItemStatus, ItemType
from planner.services import chat_actions
from tests import test_capture
from tests.test_capture import BOT, CHAT, DZ, FORUM, OWNER, news, press, says, send

env = test_capture.env  # the same fixture: the dispatcher, the «бот» topic and the silent mode

MSK = ZoneInfo("Europe/Moscow")


def done(words, text="Предлагаю закрыть"):
    return says(text, action="done", action_arg=words)


def yes_no(sent):
    (row,) = sent.kb.inline_keyboard
    assert [b.text for b in row] == ["✅ Да", "✖ Нет"]
    return int(row[0].callback_data.split(":")[1])


async def _item(env, title, *, day=None, type=ItemType.TASK, topic="summary", stage=None, **meta):
    return await env.ctx.items.insert(Item(type=type, title=title, status=ItemStatus.ACTIVE, topic=topic, stage=stage,
                                           start_at=datetime(2026, 10, day, tzinfo=MSK) if day else None,
                                           all_day=bool(day), meta=meta))


# --- «сделал X» ---------------------------------------------------------------------------------------------

async def test_done_proposes_the_matching_item_and_closes_it_only_on_yes(env):
    item = await _item(env, "лаба по стате", day=20, type=ItemType.DEADLINE, topic="itmo")
    await _item(env, "купить воду")
    env.llm.responses["assistant"] = done("лаба стат", text="Закрыл лабу!")
    await send(env, "сдал лабу по стате", msg_id=301)
    sent = env.tg.sent[-1]
    assert sent.text.startswith("<b>Закрыть?</b> лаба по стате · до вт 20.10")  # not the model's «закрыл»
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.ACTIVE  # nothing changed yet
    assert "закрыл" in await chat_actions.resolve(env.ctx, yes_no(sent), True)
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DONE
    assert "уже решено" in await chat_actions.resolve(env.ctx, yes_no(sent), True)
    assert await env.ctx.items.by_source(CHAT, 301) == []  # an action, never a capture


async def test_done_on_no_changes_nothing(env):
    item = await _item(env, "купить воду")
    env.llm.responses["assistant"] = done("купить вода")
    await send(env, "купил воду", msg_id=302)
    assert "ничего не меняю" in await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), False)
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.ACTIVE


async def test_done_without_a_matching_item_says_so_without_buttons(env):
    await _item(env, "купить воду")
    env.llm.responses["assistant"] = done("отчёт по физике")
    await send(env, "сдал отчёт по физике", msg_id=303)
    sent = env.tg.sent[-1]
    assert "Не нашёл в плане" in sent.text and "отчёт по физике" in sent.text and sent.kb is None


async def test_done_picks_the_nearest_of_equal_matches_and_skips_closed_notes_and_routines(env):
    await _item(env, "лаба python", day=30, type=ItemType.DEADLINE)
    near = await _item(env, "лаба python", day=18, type=ItemType.DEADLINE)
    gone = await _item(env, "лаба python", day=17, type=ItemType.DEADLINE)
    await env.ctx.items.update(gone.copy(status=ItemStatus.DONE))
    await _item(env, "лаба python", type=ItemType.NOTE, topic="it")
    await _item(env, "лаба python", day=17, rrule="FREQ=WEEKLY", routine=True)
    env.llm.responses["assistant"] = done("питон лабу")
    await send(env, "сделал лабу по питону", msg_id=304)
    await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), True)
    assert (await env.ctx.items.get(near.id)).status == ItemStatus.DONE


async def test_done_on_a_study_item_advances_its_stage_like_the_evening_button(env):
    item = await _item(env, "лаба по стате", day=20, type=ItemType.DEADLINE, topic="itmo", stage="do")
    env.llm.responses["assistant"] = done("лаба стат")
    await send(env, "сделал лабу по стате", msg_id=305)
    assert "сделать → задефать" in env.tg.sent[-1].text
    assert "задефать" in await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), True)
    after = await env.ctx.items.get(item.id)
    assert (after.status, after.stage) == (ItemStatus.ACTIVE, "defend")


async def test_done_on_an_item_closed_meanwhile_changes_nothing(env):
    item = await _item(env, "купить воду")
    env.llm.responses["assistant"] = done("купить вода")
    await send(env, "купил воду", msg_id=306)
    await env.ctx.actions.drop(item.id)
    assert "уже" in await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), True)
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DROPPED


async def test_the_prompt_names_the_done_action():
    assert "done —" in chat_actions.prompt_part()


# --- an edit of a recorded message ----------------------------------------------------------------------------

async def edit(env, text, *, msg_id, thread=BOT):
    env.n += 1
    msg = Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc), chat=FORUM,
                  from_user=User(id=OWNER, is_bot=False, first_name="P"), text=text, message_thread_id=thread,
                  is_topic_message=True, edit_date=int(datetime(2026, 10, 16, 9, 5, tzinfo=timezone.utc).timestamp()))
    await env.dp.feed_update(env.bot, Update(update_id=env.n, edited_message=msg))


def receipt(env):
    return next(s for s in env.tg.sent if s.buttons() and s.buttons()[0].startswith("cap:"))


async def test_an_edit_updates_the_same_item_and_the_receipt(env):
    env.llm.rules = {"до 25.11": {"type": "deadline", "title": "дз вычгем", "date": "2026-11-25"}, **DZ}
    env.llm.responses["assistant"] = news()
    await send(env, "выложили дз по вычгему до 24.11", msg_id=401)
    (item,) = await env.ctx.items.by_source(CHAT, 401)
    env.llm.responses["assistant"] = news(lines="дз вычгем до 25.11")
    await edit(env, "выложили дз по вычгему до 25.11", msg_id=401)
    (after,) = await env.ctx.items.by_source(CHAT, 401)
    assert after.id == item.id and after.start_at.date().isoformat() == "2026-11-25"
    assert after.status == ItemStatus.ACTIVE
    assert receipt(env).text == "📌 дз вычгем · до ср 25.11 · itmo" and receipt(env).buttons() == ["cap:1:undo"]
    assert len(env.tg.sent) == 1  # no new answer or receipt: the old one is edited
    # the model saw the plan without this message's own item, or it would say «already in the plan»
    assert "дз вычгем (дедлайн)" not in env.llm.requests[-1].content
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM assistant_turns WHERE text LIKE '%25.11%'") == 0


async def test_a_deed_edited_out_of_the_message_is_dropped_not_done(env):
    env.llm.responses["assistant"] = news(lines="дз вычгем до 24.11\nкупить воду", topic="summary")
    await send(env, "дз по вычгему до 24.11 и купить воду", msg_id=402)
    assert len(await env.ctx.items.by_source(CHAT, 402)) == 2
    env.llm.responses["assistant"] = news(lines="дз вычгем до 24.11", topic="summary")
    await edit(env, "дз по вычгему до 24.11", msg_id=402)
    status = {i.title: i.status for i in await env.ctx.items.by_source(CHAT, 402)}
    assert status == {"дз вычгем": ItemStatus.ACTIVE, "купить воду": ItemStatus.DROPPED}
    assert receipt(env).text == "📌 дз вычгем · до вт 24.11 · summary"


async def test_an_edit_of_a_note_updates_it_without_the_model(env):
    env.llm.responses["assistant"] = news(topic="it", lines="")
    await send(env, "идея: бот для зала", msg_id=403)
    (note,) = await env.ctx.items.by_source(CHAT, 403)
    calls = len(env.llm.calls)
    await edit(env, "идея: бот для зала с графиком весов", msg_id=403)
    (after,) = await env.ctx.items.by_source(CHAT, 403)
    assert after.id == note.id and "графиком весов" in after.title and after.status == ItemStatus.ACTIVE
    assert [t for t, _, _ in env.llm.calls[calls:]] == []


async def test_edits_of_messages_that_recorded_nothing_are_ignored(env):
    env.llm.responses["assistant"] = says("успеешь")
    await send(env, "успею дз до четверга?", msg_id=404)
    calls, sent = len(env.llm.calls), len(env.tg.sent)
    await edit(env, "успею дз до пятницы?", msg_id=404)
    assert len(env.llm.calls) == calls and len(env.tg.sent) == sent


async def test_an_edit_after_ne_to_is_ignored(env):
    env.llm.responses["assistant"] = news()
    await send(env, "выложили дз по вычгему до 24.11", msg_id=405)
    await press(env, receipt(env))
    calls = len(env.llm.calls)
    await edit(env, "выложили дз по вычгему до 25.11", msg_id=405)
    assert len(env.llm.calls) == calls
    assert [i.status for i in await env.ctx.items.by_source(CHAT, 405)] == [ItemStatus.DROPPED]


async def test_an_edit_the_model_no_longer_takes_for_news_changes_nothing(env):
    env.llm.responses["assistant"] = news()
    await send(env, "выложили дз по вычгему до 24.11", msg_id=406)
    env.llm.responses["assistant"] = says("ок")
    await edit(env, "выложили дз по вычгему до 24.11, а успею?", msg_id=406)
    (item,) = await env.ctx.items.by_source(CHAT, 406)
    assert item.status == ItemStatus.ACTIVE and receipt(env).text.startswith("📌 дз вычгем")
    assert len(env.tg.sent) == 1


async def test_ne_to_after_an_edit_that_added_a_deed_takes_back_both(env):
    env.llm.responses["assistant"] = news(topic="summary")
    await send(env, "выложили дз по вычгему до 24.11", msg_id=407)
    env.llm.responses["assistant"] = news(lines="дз вычгем до 24.11\nкупить воду", topic="summary")
    await edit(env, "выложили дз по вычгему до 24.11 и купить воду", msg_id=407)
    assert "купить воду" in receipt(env).text
    assert await press(env, receipt(env)) == "Убрал"
    assert {i.status for i in await env.ctx.items.by_source(CHAT, 407)} == {ItemStatus.DROPPED}


async def test_quick_edits_apply_in_order_even_when_the_first_answer_is_slow(env):
    import asyncio

    env.llm.rules = {"до 26.11": {"type": "deadline", "title": "дз вычгем", "date": "2026-11-26"},
                     "до 25.11": {"type": "deadline", "title": "дз вычгем", "date": "2026-11-25"}, **DZ}
    env.llm.responses["assistant"] = news()
    await send(env, "выложили дз по вычгему до 24.11", msg_id=408)
    from planner.services import assistant

    real = assistant.capture_again

    async def slow_first(ctx, msg, exclude):
        if "25.11" in msg.text:
            await asyncio.sleep(0.05)
        env.llm.responses["assistant"] = news(lines=f"дз вычгем до {msg.text[-5:]}")
        return await real(ctx, msg, exclude)

    assistant.capture_again = slow_first
    try:
        await asyncio.gather(edit(env, "выложили дз по вычгему до 25.11", msg_id=408),
                             edit(env, "выложили дз по вычгему до 26.11", msg_id=408))
    finally:
        assistant.capture_again = real
    (item,) = [i for i in await env.ctx.items.by_source(CHAT, 408) if i.is_open]
    assert item.start_at.date().isoformat() == "2026-11-26"


async def test_ne_to_takes_back_a_deed_an_edit_added_even_after_its_date_moved(env):
    env.llm.responses["assistant"] = news(topic="summary")
    await send(env, "выложили дз по вычгему до 24.11", msg_id=409)
    env.llm.responses["assistant"] = news(lines="дз вычгем до 24.11\nкупить воду", topic="summary")
    await edit(env, "выложили дз по вычгему до 24.11 и купить воду", msg_id=409)
    water = next(i for i in await env.ctx.items.by_source(CHAT, 409) if i.title == "купить воду")
    await env.ctx.actions.set_date(water.id, date(2026, 10, 23))
    assert await press(env, receipt(env)) == "Убрал"
    assert {i.status for i in await env.ctx.items.by_source(CHAT, 409)} == {ItemStatus.DROPPED}


# --- an action and a deed in one message, the model gives both. After done, drop and skip the deed is
# recorded with its own receipt; after move, setting and remember
# it is not (there the news is mostly the action's twin), and the code says so under the proposal ----------------

async def test_a_close_and_a_deed_record_the_second(env):
    item = await _item(env, "лаба по стате", day=20, type=ItemType.DEADLINE, topic="itmo")
    env.llm.responses["assistant"] = says("Предлагаю закрыть.", action="done", action_arg="лаба стат", capture="yes",
                                          capture_topic="summary", capture_lines="купить молоко завтра")
    await send(env, "сдал лабу по стате, и надо купить молоко завтра", msg_id=340)
    proposal = next(s for s in env.tg.sent if s.text.startswith("<b>Закрыть?</b> лаба по стате"))
    assert "Второе не записал" not in "\n".join(s.text for s in env.tg.sent)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 340)] == ["купить молоко завтра"]
    assert "закрыл" in await chat_actions.resolve(env.ctx, yes_no(proposal), True)
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DONE


async def test_a_move_and_a_deed_say_the_second_was_not_recorded(env):
    await _item(env, "лаба по стате", day=20, type=ItemType.DEADLINE, topic="itmo")
    env.llm.responses["assistant"] = says("Предлагаю перенести.", action="move", action_arg="itmo: лаба стат",
                                          capture="yes", capture_topic="summary", capture_lines="купить молоко завтра")
    await send(env, "лабу по стате в itmo, и надо купить молоко завтра", msg_id=342)
    assert "Второе не записал: «купить молоко завтра»" in env.tg.sent[-1].text
    assert await env.ctx.items.by_source(CHAT, 342) == []  # the proposal only: nothing recorded


async def test_one_intent_says_nothing_of_a_second(env):
    await _item(env, "лаба по стате", day=20, type=ItemType.DEADLINE, topic="itmo")
    env.llm.responses["assistant"] = done("лаба стат")
    await send(env, "сдал лабу по стате", msg_id=341)
    assert "Второе не записал" not in env.tg.sent[-1].text
