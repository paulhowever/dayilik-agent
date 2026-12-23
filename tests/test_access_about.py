"""The wizard's first two questions — «Как к тебе обращаться?» (his
Telegram name as the button, another one typed in the chat) and «Чем занимаешься?». The morning's head says the name;
«Учусь» joins no study layer (the owner adds a guest); every answer lives in his own base and /undo takes it
back. Through the production dispatcher with a guest's production features."""

import pytest

from planner.features.proactive import about
from planner.features.proactive.morning import build_morning
from planner.models import Item, ItemStatus, ItemType
from planner.services.access import wizard
from aiogram.types import Update

from tests.test_access import UID, UID2, buttons, dm, let_in, press, say, to
from tests.test_access_wizard import (  # noqa: F401 - env: a fixture
    BEGIN, INVITE, MARKETS, MORNING, SKIP, WORDS, edits, env)

# The chat wizard is not reached any more (the setup is «Твоё утро» in the app, tests/test_setup_in_app.py);
# these tests drive its machine while it is still in the code.
pytestmark = pytest.mark.skip(reason="the chat wizard is reached no more; its removal is the next step")

NAME, WHAT = "wiz:name:", "wiz:occupation:"
ASK_NAME = "1 из 4. Как к тебе обращаться?\nДругое имя — ответь на это сообщение."
ASK_WHAT = "2 из 4. Чем занимаешься?"


async def at_name(e, uid=UID, **who):
    await say(e, uid, "/start", **who)
    await press(e, 1, f"acc:ok:{uid}")
    await press(e, uid, "acc:yes")
    await press(e, uid, BEGIN)
    return e.ctx.tenants.get(uid)


async def reply(e, uid, text, *, under=None):
    """His words as a reply to the wizard's own message (or to `under`)."""
    e.n += 1
    asked = under if under is not None else await e.ctx.tenants.get(uid).kv.get(wizard.MSG)
    message = dm(uid, text, e.n).model_copy(update={"reply_to_message": dm(uid, "вопрос", asked)})
    await e.dp.feed_update(e.bot, Update(update_id=e.n, message=message))


async def deed(t, clock):
    await t.items.insert(Item(type=ItemType.TASK, title="сдать отчёт", topic="summary", all_day=True,
                              status=ItemStatus.ACTIVE, start_at=clock.now()))


async def test_the_name_from_telegram_and_work_come_first_and_the_morning_says_the_name(env, clock):  # noqa: F811
    t = await let_in(env)
    assert [b.text for row in to(env, UID)[-1].reply_markup.inline_keyboard for b in row] == ["Начать · 4 вопроса"]
    await press(env, UID, BEGIN)
    first = to(env, UID)[-1]
    assert first.text == ASK_NAME and buttons(first) == [NAME + "tg", NAME + SKIP]
    assert first.reply_markup.inline_keyboard[0][0].text == "Гость"  # his first name in Telegram

    await press(env, UID, NAME + "tg")
    assert edits(env)[-1].text == f"Имя: Гость\n\n{ASK_WHAT}"
    assert buttons(edits(env)[-1]) == [WHAT + "study", WHAT + "work", WHAT + "other", WHAT + SKIP]
    await press(env, UID, WHAT + "work")
    assert edits(env)[-1].text == "Имя: Гость\nЗанятие: работаю\n\n3 из 4. Курсы и крипта в утре?"
    assert await t.kv.get("call_name") == "Гость" and await t.kv.get("occupation") == "work"
    assert not await t.kv.has("study_group")  # «Работаю»: no study layer
    for key in (MARKETS, MORNING):
        await press(env, UID, key + SKIP)
    assert edits(env)[-1].text == f"Настроил: имя Гость · занятие — работаю.\n{WORDS}\n\n{INVITE}"

    await deed(t, clock)
    assert (await build_morning(t, clock.today())).startswith("☀️ <b>Гость, план на ")
    assert (await build_morning(env.ctx, clock.today()) or "☀️ <b>План на ").startswith("☀️ <b>План на ")  # the owner


async def test_study_joins_no_layer_and_the_summary_says_who_adds_him(env):  # noqa: F811
    t = await at_name(env)
    await press(env, UID, NAME + SKIP)
    await press(env, UID, WHAT + "study")
    assert await t.kv.get("occupation") == "study" and not await t.kv.has("study_group")
    for key in (MARKETS, MORNING):
        await press(env, UID, key + SKIP)
    lines = edits(env)[-1].text.split("\n")
    assert lines[0] == "Настроил: занятие — учусь." and lines[1].startswith("Пары своей группы тебе подключает ")
    assert "{owner}" not in lines[1]


async def test_a_name_is_a_reply_to_the_question_and_a_plain_word_stays_a_deed(env, clock):  # noqa: F811
    """A deed («Стирка») typed while the name's question is up is not taken as a name."""
    t = await at_name(env)
    for words in ("Стирка", "завтра в 10 созвон с научруком"):
        await say(env, UID, words)  # his deed, as before the question: the question stays
        assert await t.kv.get(wizard.WIZARD) == "name" and not await t.kv.has("call_name")
    assert [i.title.lower() for i in await t.items.query()][:1] == ["стирка"]
    await reply(env, UID, "Паша", under=999)  # a reply to another message is not an answer
    assert not await t.kv.has("call_name")
    await reply(env, UID, "купить молоко и хлеб")  # a reply that is no name: the question stays
    assert not await t.kv.has("call_name") and await t.kv.get(wizard.WIZARD) == "name"
    sent = len(to(env, UID))
    await reply(env, UID, " Лис ")
    assert await t.kv.get("call_name") == "Лис" and await t.kv.get(wizard.WIZARD) == "occupation"
    assert len(to(env, UID)) == sent + 1 and to(env, UID)[-1].text == f"Имя: Лис\n\n{ASK_WHAT}"  # under his words
    await reply(env, UID, "Волк")  # the name's question is over: words are words again
    assert await t.kv.get("call_name") == "Лис"
    await deed(t, clock)
    assert (await build_morning(t, clock.today())).startswith("☀️ <b>Лис, план на ")


async def test_before_begin_a_word_is_not_a_name(env):  # noqa: F811
    t = await let_in(env)
    await reply(env, UID, "Лис", under=1)
    assert not await t.kv.has("call_name") and await t.kv.get(wizard.WIZARD) == wizard.BEGIN


async def test_an_undo_takes_each_answer_back_and_out_of_the_summary(env, clock):  # noqa: F811
    t = await at_name(env)
    await press(env, UID, NAME + "tg")
    await press(env, UID, WHAT + "other")
    await say(env, UID, "/undo")
    assert not await t.kv.get("occupation") and await t.kv.get("call_name") == "Гость"
    await press(env, UID, MARKETS + SKIP)
    assert edits(env)[-1].text == "Имя: Гость\n\n4 из 4. Во сколько присылать план дня?"
    await say(env, UID, "/undo")
    assert not await t.kv.get("call_name")
    await press(env, UID, MORNING + SKIP)
    assert edits(env)[-1].text == f"Оставил всё как было.\n{WORDS}\n\n{INVITE}"
    await deed(t, clock)
    assert (await build_morning(t, clock.today())).startswith("☀️ <b>План на ")


async def test_back_asks_the_name_again_and_the_new_one_is_kept(env):  # noqa: F811
    t = await at_name(env)
    await press(env, UID, NAME + "tg")
    assert await wizard.back(t) and (await wizard.view(t))["key"] == "name"
    await env.access.go_on(t)
    assert edits(env)[-1].text == ASK_NAME  # an answer is not above its own question
    await reply(env, UID, "Лис")
    assert await t.kv.get("call_name") == "Лис"
    for key in (WHAT, MARKETS, MORNING):
        await press(env, UID, key + SKIP)
    assert edits(env)[-1].text.startswith("Настроил: имя Лис.\n")
    await say(env, UID, "/undo")  # the second name goes: the first one is back, in his base and in the summary
    assert await t.kv.get("call_name") == "Гость"
    assert [line for line, _, _ in await wizard.kept(t)] == ["Имя: Гость"]


async def test_two_guests_answers_stay_in_their_own_bases(env, clock):  # noqa: F811
    one = await at_name(env, UID)
    two = await at_name(env, UID2, name="Сосед", username=None)
    assert to(env, UID2)[-1].reply_markup.inline_keyboard[0][0].text == "Сосед"
    await press(env, UID, NAME + "tg")
    await press(env, UID, WHAT + "study")
    assert not await two.kv.has("call_name") and await two.kv.get(wizard.WIZARD) == "name"
    await reply(env, UID2, "Кит")
    await press(env, UID2, WHAT + "work")
    assert (await one.kv.get("call_name"), await one.kv.get("occupation")) == ("Гость", "study")
    assert (await two.kv.get("call_name"), await two.kv.get("occupation")) == ("Кит", "work")
    assert not await env.ctx.kv.has("call_name") and not await env.ctx.kv.has("occupation")  # the owner's base
    assert one.db.path != two.db.path
    for t in (one, two):
        await deed(t, clock)
    assert (await build_morning(one, clock.today())).startswith("☀️ <b>Гость, план на ")
    assert (await build_morning(two, clock.today())).startswith("☀️ <b>Кит, план на ")
    assert "Кит" not in "".join(getattr(m, "text", None) or "" for m in to(env, UID) + edits(env, UID))


async def test_a_telegram_name_with_a_tag_is_shown_without_it_and_an_empty_one_has_no_button(env):  # noqa: F811
    await at_name(env, name="<b>Я</b> & ты")
    first = to(env, UID)[-1]
    assert first.reply_markup.inline_keyboard[0][0].text == "bЯ/b ты"
    assert about.name_line("a<b") == "Имя: a&lt;b"  # escaped where it is rendered too, not by the strip alone
    await at_name(env, UID2, name="&", username=None)
    assert buttons(to(env, UID2)[-1]) == [NAME + SKIP]


async def test_the_app_gets_the_same_two_questions_with_the_hint(env):  # noqa: F811
    t = await let_in(env)
    assert await wizard.view(t) == {"key": "name", "n": 1, "of": 4, "text": "Как к тебе обращаться?",
                                    "options": [["Гость", "tg"]], "hint": "Другое имя — ответь в чате на вопрос."}
    assert await env.access.wizard_press(t, "begin", "go") and await env.access.wizard_press(t, "name", "tg")
    assert await wizard.view(t) == {"key": "occupation", "n": 2, "of": 4, "text": "Чем занимаешься?",
                                    "options": [["Учусь", "study"], ["Работаю", "work"], ["Другое", "other"]]}
    assert await env.access.wizard_press(t, "occupation", "=учусь") is None  # words answer only a question that asks
    assert await env.access.wizard_press(t, "occupation", "work") and await wizard.back(t) and await wizard.back(t)
    assert await env.access.wizard_press(t, "name", "=купить молоко и хлеб") is None  # not a name
