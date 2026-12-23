"""Chat with the model in the «бот» topic; strangers in private chats."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from aiogram.types import Chat, Message, Update, User

from planner.features import load_features
from planner.llm.base import BudgetExceeded
from planner.models import Item, ItemStatus, ItemType
from planner.services import assistant
from tests.fakes import CHAT, OWNER, make_env, make_msg, wired
from tests.test_capture import news

MSK = ZoneInfo("Europe/Moscow")
FORUM = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")
BOT_THREAD = 90
GUEST = 555
STRANGER = 777


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, features=load_features(("praise",)), data_dir=str(tmp_path),
                       allowed_users=f"{GUEST}, {OWNER}")
    await e.ctx.topics.upsert(BOT_THREAD, "бот")
    e.llm.responses["assistant"] = lambda content: {"text": "ответ <модели>"}
    async with wired(e):
        yield e


async def feed(env, text, *, user=OWNER, chat=FORUM, thread=BOT_THREAD, msg_id=None, reply_to=None):
    env.n += 1
    kw = {"message_thread_id": thread, "is_topic_message": True} if thread is not None else {}
    if reply_to is not None:
        kw["reply_to_message"] = Message(message_id=reply_to, date=datetime(2026, 10, 16, 8, 0, tzinfo=timezone.utc),
                                         chat=chat, from_user=User(id=1, is_bot=True, first_name="bot"), text="Время?")
    msg = Message(message_id=msg_id or 100 + env.n, date=datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc),
                  chat=chat, from_user=User(id=user, is_bot=False, first_name="P"), text=text, **kw)
    await env.dp.feed_update(env.bot, Update(update_id=env.n, message=msg))


def contents(env):
    return [c for task, _, c in env.llm.calls if task == "assistant"]


async def test_message_in_bot_topic_gets_a_model_answer_and_no_plan_items(env):
    await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title="стату деф", status=ItemStatus.ACTIVE,
                                    start_at=datetime.combine(date(2026, 10, 22), time(), tzinfo=MSK), all_day=True))
    await feed(env, "успею стату до четверга?", msg_id=201)
    (sent,) = env.tg.sent
    assert sent.thread_id == BOT_THREAD and sent.reply_to == 201
    assert sent.text == "ответ &lt;модели&gt;"  # escaped for HTML
    (content,) = contents(env)
    assert "стату деф (дедлайн)" in content and "Новое сообщение: успею стату до четверга?" in content
    assert await env.ctx.items.by_source(CHAT, 201) == []


async def test_follow_up_carries_the_previous_turns(env):
    await feed(env, "что у меня завтра?")
    await feed(env, "а послезавтра?")
    second = contents(env)[1]
    assert "Собеседник: что у меня завтра?" in second and "Ты: ответ <модели>" in second


async def test_profile_from_about_md_goes_into_the_system_prompt(env, tmp_path):
    env.ctx.path("about.md").parent.mkdir(parents=True, exist_ok=True)
    env.ctx.path("about.md").write_text("Люблю короткие ответы.", encoding="utf-8")
    system = await assistant.system_prompt(env.ctx)
    assert "Люблю короткие ответы" in system and "тренировки обычно в 19:00" in system


async def test_docs_items_never_reach_the_model(env):
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="паспорт 1234", status=ItemStatus.ACTIVE, topic="docs"))
    await feed(env, "что по документам?")
    assert "паспорт" not in contents(env)[0]


async def test_items_of_ignored_topics_never_reach_the_model(env):
    """reminds, yt, eng and the like: the bot does not touch them at all, the model never sees their items."""
    day = env.clock.today()
    for topic in ("reminds", "yt", "check_list"):
        await env.ctx.items.insert(Item(type=ItemType.TASK, title=f"секрет {topic}", status=ItemStatus.ACTIVE,
                                        topic=topic))
        await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title=f"срок {topic}", status=ItemStatus.ACTIVE,
                                        topic=topic, start_at=datetime(day.year, day.month, day.day, 18,
                                                                       tzinfo=env.clock.tz)))
    await feed(env, "что у меня?")
    assert "секрет" not in contents(env)[0] and "срок" not in contents(env)[0]


async def test_budget_exhausted_is_said_plainly(env):
    def over(_):
        raise BudgetExceeded("limit")

    env.llm.responses["assistant"] = over
    await feed(env, "привет")
    assert "лимит" in env.tg.sent[0].text


async def test_commands_in_bot_topic_never_reach_the_model(env):
    await feed(env, "/nosuchcommand")
    assert contents(env) == []


async def test_stranger_in_private_without_the_access_service_gets_nothing(env):
    """With OWNER_ID set the access service answers strangers (tests/test_access.py); without it, silence."""
    dm = Chat(id=STRANGER, type="private")
    await feed(env, "привет", user=STRANGER, chat=dm, thread=None)
    assert env.tg.sent == [] and contents(env) == []


async def test_stranger_in_the_group_is_still_ignored(env):
    await feed(env, "привет", user=STRANGER)
    assert env.tg.sent == [] and contents(env) == []


# --- the owner's topics: ideas are remembered, the bot only talks in «бот» ---------------------------


async def test_dated_news_filed_into_work_is_still_parsed(env):
    """work is a note topic (the whole message is the note), but a dated one is an event: filed from «бот»."""
    env.llm.rules["созвон"] = {"type": "event", "date": "2026-10-21", "start_time": "15:00"}
    env.llm.responses["assistant"] = news(topic="work", lines="")
    await feed(env, "созвон в ср 15:00", msg_id=302)
    (item,) = await env.ctx.items.by_source(CHAT, 302)
    assert (item.type, item.topic) == (ItemType.EVENT, "work")
    assert (item.start_at.day, item.start_at.hour) == (21, 15)


async def test_assistant_sees_recent_notes_but_never_docs(env):
    env.llm.responses["assistant"] = news(topic="it", lines="")  # an idea written to «бот», filed into it
    await feed(env, "идея: бот сам считает подходы", msg_id=303)
    await env.ctx.messages.upsert(make_msg("паспорт 4510 123456", msg_id=304, thread_id=30, topic="docs"))
    env.llm.responses["assistant"] = lambda content: {"text": "ответ"}
    await feed(env, "разверни мою последнюю идею")
    content = contents(env)[-1]
    assert "[it, 16.10] идея: бот сам считает подходы" in content and "паспорт" not in content


async def test_a_note_filed_into_me_never_reaches_the_model(env):
    """capture may file a note into me from «бот»; the chat
    model never reads it back. The it note beside it is the positive control."""
    env.llm.responses["assistant"] = news(topic="me", lines="")
    await feed(env, "хочу научиться играть на гитаре", msg_id=306)
    env.llm.responses["assistant"] = news(topic="it", lines="")
    await feed(env, "идея: бот сам считает подходы", msg_id=307)
    env.clock.set(env.clock.now() + timedelta(hours=4))  # past the chat history window: only the note tail is left
    env.llm.responses["assistant"] = lambda content: {"text": "ответ"}
    await feed(env, "что у меня из идей и желаний?")
    content = contents(env)[-1]
    assert "идея: бот сам считает подходы" in content
    assert [line for line in content.splitlines() if "гитар" in line] == []


@pytest.mark.parametrize("role", ["summary", "itmo", "it", "work", "me", "gym", "docs"])
async def test_bot_never_posts_into_the_owners_topics(env, role):
    assert role in await env.ctx.kv.get("quiet_topics")


@pytest.mark.parametrize(("raw", "html"), [
    ("<b>Завтра</b>\n• справка", "<b>Завтра</b>\n• справка"),
    ("**Завтра**, `код`", "<b>Завтра</b>, <code>код</code>"),
    ("## План\n- лаба\n- дз", "<b>План</b>\n• лаба\n• дз"),
    ("<a href='x'>ссылка</a> & 3 < 5", "&lt;a href='x'&gt;ссылка&lt;/a&gt; &amp; 3 &lt; 5"),
    ("<b>не закрыт", "не закрыт"),
    ("<b><i>криво</b></i>", "криво"),
])
def test_answer_formatting_is_safe_telegram_html(raw, html):
    assert assistant.to_html(raw) == html


async def test_renaming_the_bot_topic_keeps_it_the_bot_chat(env):
    await env.ctx.topics.rename(BOT_THREAD, "мои вопросики")
    assert await env.ctx.topics.role_for(BOT_THREAD) == "bot"
    await env.ctx.topics.rename(BOT_THREAD, "asks")
    assert await env.ctx.topics.role_for(BOT_THREAD) == "bot"
    await env.ctx.topics.rename(BOT_THREAD, "итмо")  # a name that means another role does switch it
    assert await env.ctx.topics.role_for(BOT_THREAD) == "itmo"


async def test_heartbeat_job_writes_a_fresh_file(env, tmp_path):
    from planner.scheduler import _heartbeat_job

    await _heartbeat_job(env.ctx)
    assert (tmp_path / "heartbeat").read_text().startswith("2026-10-16T12:00")


async def test_one_broken_model_answer_is_retried(env):
    from planner.llm.base import LLMError

    calls = []

    def flaky(content):
        calls.append(1)
        if len(calls) == 1:
            raise LLMError("assistant: invalid JSON from gigachat")
        return {"text": "со второго раза"}

    env.llm.responses["assistant"] = flaky
    await feed(env, "привет")
    assert env.tg.sent[0].text == "со второго раза" and len(calls) == 2


async def test_two_broken_answers_say_so_plainly(env):
    from planner.llm.base import LLMError

    def broken(content):
        raise LLMError("assistant: invalid JSON from gigachat")

    env.llm.responses["assistant"] = broken
    await feed(env, "привет")
    assert "не отвечает" in env.tg.sent[0].text


async def test_quotes_and_matches_reach_the_model_only_when_asked(env):
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="Севилья — Реал", status=ItemStatus.ACTIVE,
                                    topic="sport", start_at=datetime(2026, 10, 17, 22, 0, tzinfo=MSK)))
    await feed(env, "выложили дз по вычгему до 24.11")
    assert "Севилья" not in contents(env)[0]
    await feed(env, "во сколько сегодня матч?")
    assert "Севилья" in contents(env)[1]


def test_the_role_forbids_extras_and_fake_promises():
    assert "ровно на то" in assistant.ROLE and "добавил в план" in assistant.ROLE


# --- «напомни …» -------------------------------------------------------------------------------

async def test_remind_sets_one_message_at_the_asked_time(env):
    from planner.services import reminders

    env.llm.responses["reminder"] = lambda content: {"is_reminder": True, "when": "2026-10-16 18:00",
                                                     "text": "позвонить маме"}
    await feed(env, "напомни в 18 позвонить маме", msg_id=401)
    (confirm,) = env.tg.sent
    assert confirm.text.startswith("⏰ ок,") and "18:00 — позвонить маме" in confirm.text
    assert confirm.reply_to == 401 and contents(env) == []  # the chat model is not asked
    assert await reminders.send_due(env.ctx) == 0  # 12:00 now: not yet
    env.clock.set(datetime(2026, 10, 16, 18, 0, tzinfo=MSK))
    assert await reminders.send_due(env.ctx) == 1
    assert env.tg.sent[-1].text == "⏰ позвонить маме" and env.tg.sent[-1].thread_id == BOT_THREAD
    assert await reminders.send_due(env.ctx) == 0  # once


async def test_remind_snooze_and_cancel(env):
    from planner.services import reminders

    due = datetime(2026, 10, 16, 18, 0, tzinfo=MSK)
    rid = await reminders.add(env.ctx, "лаба", due, chat_id=CHAT, thread_id=BOT_THREAD)
    env.clock.set(due)
    await reminders.send_due(env.ctx)
    assert await reminders.snooze(env.ctx, rid, 15) == datetime(2026, 10, 16, 18, 15, tzinfo=MSK)
    # «Завтра» on the ring at 18:15: the same time the next day
    env.clock.set(datetime(2026, 10, 16, 18, 15, tzinfo=MSK))
    assert await reminders.send_due(env.ctx) == 1
    assert await reminders.snooze(env.ctx, rid, 24 * 60) == datetime(2026, 10, 17, 18, 15, tzinfo=MSK)
    assert await reminders.cancel(env.ctx, rid) == "лаба"
    assert await reminders.upcoming(env.ctx) == []


async def test_a_double_tap_on_tomorrow_moves_the_reminder_one_day_only(env):
    """Two «Завтра» callbacks for one ring (a double tap before the edit took the keyboard away) — one day,
    and the second press changes nothing."""
    import asyncio

    from planner.services import reminders

    due = datetime(2026, 10, 16, 18, 0, tzinfo=MSK)
    rid = await reminders.add(env.ctx, "лаба", due, chat_id=CHAT, thread_id=BOT_THREAD)
    env.clock.set(due)
    await reminders.send_due(env.ctx)
    got = await asyncio.gather(reminders.snooze(env.ctx, rid, 24 * 60), reminders.snooze(env.ctx, rid, 24 * 60))
    assert sorted(got, key=str) == [datetime(2026, 10, 17, 18, 0, tzinfo=MSK), None]
    assert await reminders.snooze(env.ctx, rid, 24 * 60) is None  # a late third press: still one day
    assert [d for _, d, _ in await reminders.upcoming(env.ctx)] == [datetime(2026, 10, 17, 18, 0, tzinfo=MSK)]


async def test_remind_question_goes_to_the_chat_model(env):
    env.llm.responses["reminder"] = lambda content: {"is_reminder": False, "when": "", "text": ""}
    await feed(env, "напомни, что у меня завтра?")
    assert len(contents(env)) == 1 and env.tg.sent[0].text == "ответ &lt;модели&gt;"


async def test_remind_without_a_time_asks_again(env):
    env.llm.responses["reminder"] = lambda content: {"is_reminder": True, "when": "", "text": "оплатить"}
    await feed(env, "напомни оплатить")
    assert "не понял, когда" in env.tg.sent[0].text


def test_a_leading_remind_word_is_a_reminder():
    from planner.services.reminders import wants_reminder

    assert wants_reminder("Напомни завтра в 10 про справку") and wants_reminder("поставь напоминание на 9")
    assert not wants_reminder("напоминалка сломалась?") and not wants_reminder("что ты мне напомнишь")


async def test_remind_after_the_time_sets_it_without_the_chat_model(env):
    """«завтра в 9 напомни …» is set by code: the chat model may answer as if it were set without setting it."""
    env.llm.responses["reminder"] = lambda content: {"is_reminder": True, "when": "2026-10-17 09:00",
                                                     "text": "позвонить маме"}
    await feed(env, "завтра в 9 напомни позвонить маме", msg_id=402)
    (confirm,) = env.tg.sent
    assert confirm.text.startswith("⏰ ок,") and "09:00 — позвонить маме" in confirm.text
    assert contents(env) == []  # the chat model is not asked


def test_remind_anywhere_but_a_reminder_inside_a_deed_is_a_deed():
    from planner.services.reminders import wants_reminder

    assert wants_reminder("завтра в 9 напомни позвонить маме") and wants_reminder("в пт напомни мне про справку")
    assert wants_reminder("вечером поставь напоминание про лабу")
    assert not wants_reminder("отправить напоминание клиентам до пт")
    assert not wants_reminder("не забыть напомнить коле про долг") and not wants_reminder("он мне напомнил")


# --- praise when done lines leave the plan --------------------------------------------------------

def _plan(text, edited=None):
    from tests.fakes import make_msg

    return make_msg(text, 501, edited=edited)


@pytest.fixture
async def quiet(env):
    return env


EDIT_AT = datetime(2026, 10, 16, 13, 0, tzinfo=MSK)


async def test_rewriting_the_plan_or_dropping_far_deadlines_is_not_praised(quiet):
    env = quiet
    env.llm.rules["курсач"] = {"type": "deadline", "date": "2026-12-20"}
    lines = [f"пункт {n}" for n in range(8)] + ["курсач"]
    await env.ctx.intake.handle_message(_plan("\n".join(lines)))
    env.tg.sent.clear()
    await env.ctx.intake.handle_edit(_plan("\n".join(lines[:8]), edited=EDIT_AT))  # a far deadline removed
    await env.ctx.intake.handle_edit(_plan("новая неделя", edited=EDIT_AT))  # eight lines gone at once
    assert env.tg.sent == []


async def test_praise_can_be_switched_off(quiet):
    env = quiet
    await env.ctx.kv.set("praise", False)
    await env.ctx.intake.handle_message(_plan("занести справку\nкупить воду"))
    env.tg.sent.clear()
    await env.ctx.intake.handle_edit(_plan("купить воду", edited=EDIT_AT))
    assert env.tg.sent == []


# --- requests that change something: proposed by the model, applied only on «Да» --------------------------

def _action_id(sent):
    (row,) = sent.kb.inline_keyboard
    assert [b.text for b in row] == ["✅ Да", "✖ Нет"]
    return int(row[0].callback_data.split(":")[1])


async def _python_lab(env):
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="Практикум по программированию на языке Python (лаба)",
                                    status=ItemStatus.ACTIVE, topic="itmo",
                                    start_at=datetime(2026, 10, 22, 15, 30, tzinfo=MSK),  # a Thursday
                                    meta={"source": "myitmo:4:2026-10-22", "schedule_key": "myitmo"}))


async def test_hide_lessons_is_proposed_and_applied_only_on_yes(env):
    from planner.services import chat_actions

    await _python_lab(env)
    env.llm.responses["assistant"] = lambda content: {
        "text": "Скрыл лабы в четверг.", "action": "hide_lessons", "action_arg": "чет питон лаба"}
    await feed(env, "не показывай лабы по python в четверг")
    sent = env.tg.sent[-1]
    assert sent.text.startswith("<b>Сделать?</b> не показывать пары «чт python лаба»\nПопадут:\n• чт, 22 окт 15:30 "
                                "Практикум по программированию на языке Python (лаба)")  # not the model's «скрыл»
    assert await env.ctx.kv.get("myitmo_hide") in (None, [])  # nothing changed yet
    assert "скрываю" in await chat_actions.resolve(env.ctx, _action_id(sent), True)
    assert await env.ctx.kv.get("myitmo_hide") == ["чт python лаба"]
    assert "уже решено" in await chat_actions.resolve(env.ctx, _action_id(sent), True)


async def test_remember_goes_into_the_prompt(env):
    from planner.services import chat_actions

    env.llm.responses["assistant"] = lambda content: {"text": "Запомню.", "action": "remember",
                                                      "action_arg": "зал теперь вт и чт"}
    await feed(env, "запомни: зал теперь вт и чт")
    await chat_actions.resolve(env.ctx, _action_id(env.tg.sent[-1]), True)
    assert "зал теперь вт и чт" in await assistant.system_prompt(env.ctx)
    assert "1. зал теперь вт и чт" in await chat_actions.memory_command(env.ctx, "")


async def test_remember_a_class_link_proposes_the_link_rule(env):
    """«запомни» with a link and a class of the study layer is a link rule with «Да», not a bare fact."""
    from planner.bot.handlers_core import settings_answer
    from planner.services import chat_actions

    zoom = "https://us02web.zoom.us/j/111222333?pwd=fakeFAKE"  # made up
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="Общее языкознание (лекция)", status=ItemStatus.ACTIVE,
                                    topic="itmo", start_at=datetime(2026, 10, 19, 10, 0, tzinfo=MSK),
                                    meta={"source": "myitmo:7:2026-10-19", "schedule_key": "myitmo",
                                          "link": "https://itmo.ktalk.ru/flow_1"}))
    env.llm.responses["assistant"] = lambda content: {
        "text": "Запомнил.", "action": "remember",
        "action_arg": "на лекцию по общему языкознанию всегда одна ссылка"}
    await feed(env, f"запомни: у лекции по общему языкознанию всегда ссылка {zoom}")
    sent = env.tg.sent[-1]
    assert sent.text.startswith("<b>Сделать?</b> ссылка для «Общее языкознание (лекция)»: Zoom")
    assert await env.ctx.kv.get("class_links") in (None, {})  # nothing changed yet
    assert "Общее языкознание (лекция)" in await chat_actions.resolve(env.ctx, _action_id(sent), True)
    assert await env.ctx.kv.get("class_links") == {"Общее языкознание (лекция)": zoom}
    memory = await chat_actions.memory_command(env.ctx, "")
    assert "Общее языкознание (лекция)" in memory and "Zoom" in memory
    assert "class_links" in await settings_answer(env.ctx, "")


async def test_an_abbreviation_of_his_subject_is_a_glossary_row_with_yes(env):
    """«яз это общее языкознание» — his abbreviation for a subject of his, with «Да»."""
    from planner.services import chat_actions

    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="Общее языкознание (лекция)", status=ItemStatus.ACTIVE,
                                    topic="itmo", start_at=datetime(2026, 10, 19, 10, 0, tzinfo=MSK),
                                    meta={"source": "myitmo:7:2026-10-19"}))
    env.llm.responses["assistant"] = lambda content: {"text": "Запомнил.", "action": "remember",
                                                      "action_arg": "гл это общее языкознание"}
    await feed(env, "гл это общее языкознание")
    sent = env.tg.sent[-1]
    assert sent.text.startswith("<b>Сделать?</b> сокращение «гл» = Общее языкознание")
    assert "гл" not in await env.ctx.glossary.all()  # nothing changed yet
    assert "гл" in await chat_actions.resolve(env.ctx, _action_id(sent), True)
    assert (await env.ctx.glossary.all())["гл"] == "Общее языкознание"


async def test_a_kind_of_work_is_no_abbreviation_of_a_subject(env):
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="Общее языкознание (лекция)", status=ItemStatus.ACTIVE,
                                    topic="itmo", start_at=datetime(2026, 10, 19, 10, 0, tzinfo=MSK),
                                    meta={"source": "myitmo:7:2026-10-19"}))
    env.llm.responses["assistant"] = lambda content: {"text": "Запомнил.", "action": "remember",
                                                      "action_arg": "дз это общее языкознание"}
    await feed(env, "дз это общее языкознание")
    assert env.tg.sent[-1].text.startswith("<b>Сделать?</b> запомнить:")


async def test_two_quick_yes_taps_apply_once(env):
    import asyncio

    from planner.services import chat_actions

    env.llm.responses["assistant"] = lambda content: {"text": "Запомню.", "action": "remember",
                                                      "action_arg": "зал теперь вт и чт"}
    await feed(env, "запомни: зал теперь вт и чт")
    action_id = _action_id(env.tg.sent[-1])
    answers = await asyncio.gather(chat_actions.resolve(env.ctx, action_id, True),
                                   chat_actions.resolve(env.ctx, action_id, True))
    assert len(await env.ctx.kv.get("memory_facts")) == 1
    assert sum("уже решено" in a for a in answers) == 1


async def test_an_allowed_setting_is_validated_and_applied(env):
    from planner.services import chat_actions

    env.llm.responses["assistant"] = lambda content: {"text": "Выключаю стикеры?", "action": "setting",
                                                      "action_arg": "ping_stickers off"}
    await feed(env, "убери стикеры из пингов")
    await chat_actions.resolve(env.ctx, _action_id(env.tg.sent[-1]), True)
    assert await env.ctx.kv.get("ping_stickers") == ""


@pytest.mark.parametrize("arg", ["quiet_topics []", "bot_topic summary", "morning_time в обед"])
async def test_protected_or_invalid_settings_get_no_buttons(env, arg):
    env.llm.responses["assistant"] = lambda content: {"text": "ок", "action": "setting", "action_arg": arg}
    await feed(env, "поменяй настройку")
    assert env.tg.sent[-1].kb is None


async def test_no_means_nothing_changes(env):
    from planner.services import chat_actions

    await _python_lab(env)
    env.llm.responses["assistant"] = lambda content: {"text": "Скрыть?", "action": "hide_lessons",
                                                      "action_arg": "python лаба"}
    await feed(env, "скрой лабы по python")
    assert "ничего не меняю" in await chat_actions.resolve(env.ctx, _action_id(env.tg.sent[-1]), False)
    assert await env.ctx.kv.get("myitmo_hide") in (None, [])


async def test_a_hide_rule_that_fits_no_lesson_gets_no_buttons(env):
    await _python_lab(env)
    env.llm.responses["assistant"] = lambda content: {"text": "ок", "action": "hide_lessons",
                                                      "action_arg": "химия"}
    await feed(env, "химию не показывай")
    assert env.tg.sent[-1].kb is None and "Не нашёл пар" in env.tg.sent[-1].text


async def test_the_model_sees_today_tomorrow_and_hidden_rules(env):
    await env.ctx.kv.set("myitmo_hide", ["чт python лаба"])
    await feed(env, "что у меня завтра?")
    content = contents(env)[-1]
    assert "Завтра (сб, 17 окт): пусто" in content
    assert "Уже скрытые пары my.itmo" in await assistant.system_prompt(env.ctx)


async def test_already_hidden_lessons_are_said_to_be_hidden(env):
    await env.ctx.kv.set("myitmo_hide", ["чт python лаба"])
    env.llm.responses["assistant"] = lambda content: {
        "text": "Предлагаю скрыть", "action": "hide_lessons",
        "action_arg": "разработка приложений на языке python (лаба) чт"}
    await feed(env, "скрой лабы по python в четверг")
    assert env.tg.sent[-1].kb is None and "уже скрываю" in env.tg.sent[-1].text


async def test_a_reply_to_the_bots_prompt_in_the_bot_topic_goes_to_its_handler(env):
    got = []

    async def handler(ctx, pending, msg):
        got.append(msg.text)

    env.ctx.pending_handlers["test_time"] = handler
    await env.ctx.pending.add(CHAT, 777, "test_time")
    await feed(env, "14:30", reply_to=777)
    assert got == ["14:30"] and contents(env) == []  # the prompt's handler, no model call
    await feed(env, "а что по плану?", reply_to=778)  # a reply to something else is still a question
    assert len(contents(env)) == 1


async def test_owners_private_chat_is_a_chat_not_the_inbox(env):
    await feed(env, "ок", chat=Chat(id=OWNER, type="private"), thread=None, msg_id=901)
    assert len(contents(env)) == 1  # the chat model answered
    assert await env.ctx.items.by_source(OWNER, 901) == [] and env.tg.copies == []  # no plan line, no copy


# --- retries, the outbox, reminders, praise ----------------------------------------------------

def _spy(env):
    kwargs_seen = []
    real = env.llm.complete

    async def spy(*args, **kwargs):
        kwargs_seen.append(kwargs)
        return await real(*args, **kwargs)

    env.llm.complete = spy
    return kwargs_seen


@pytest.mark.parametrize("error", ["refused", "truncated"])
async def test_refusals_and_cut_answers_are_not_asked_twice(env, error):
    # a second identical request would be a second paid call
    from planner.llm.base import LLMError, LLMRefused

    calls = []

    def answer(content):
        calls.append(1)
        raise LLMRefused("assistant") if error == "refused" else LLMError("assistant: output truncated")

    env.llm.responses["assistant"] = answer
    await feed(env, "привет")
    assert len(calls) == 1 and "не отвечает" in env.tg.sent[0].text


async def test_provider_down_is_retried_after_a_pause_with_room_for_a_long_answer(env, monkeypatch):
    from planner.llm.base import ProviderUnavailable

    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(assistant.asyncio, "sleep", sleep)
    seen = _spy(env)
    calls = []

    def flaky(content):
        calls.append(1)
        if len(calls) == 1:
            raise ProviderUnavailable("gigachat status 503")
        return {"text": "ок"}

    env.llm.responses["assistant"] = flaky
    await feed(env, "привет")
    assert env.tg.sent[0].text == "ок" and pauses == [assistant.RETRY_PAUSE]
    assert seen[0]["max_tokens"] >= 2000


def _bad_request(text="Bad Request: message thread not found"):
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendMessage

    return TelegramBadRequest(method=SendMessage(chat_id=CHAT, text="x"), message=text)


async def test_one_bad_outbox_row_does_not_block_the_queue(env):
    # a row Telegram rejects (or a broken keyboard) must not stop every later flush
    from tests.fakes import telegram_error

    rows = [("плохая клавиатура", "{broken"), ("в удалённый топик", None), ("хорошая", None)]
    for text, kb in rows:
        await env.ctx.db.execute(
            "INSERT INTO outbox (created_at, kind, topic, text, kb, mute_topic) VALUES (?, ?, ?, ?, ?, ?)",
            ("2026-10-16T02:00:00+03:00", "t", "bot", text, kb, None),
        )
    env.tg.fail_next("send", telegram_error("bad_request"))  # the second row: its topic is gone
    assert await env.ctx.notifier.flush_outbox() == 1
    assert [s.text for s in env.tg.sent] == ["хорошая"]
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM outbox") == 0


async def test_a_reminder_into_a_deleted_topic_goes_to_the_bot_topic_once(env, monkeypatch):
    # it is not retried every minute forever
    from planner.services import reminders

    due = datetime(2026, 10, 16, 11, 0, tzinfo=MSK)
    await reminders.add(env.ctx, "лаба", due, chat_id=CHAT, thread_id=999)
    real = env.tg.send

    async def send(text, *, thread_id=None, **kw):
        if thread_id == 999:
            raise _bad_request()
        return await real(text, thread_id=thread_id, **kw)

    monkeypatch.setattr(env.tg, "send", send)
    await reminders.send_due(env.ctx)
    await reminders.send_due(env.ctx)
    assert [(s.text, s.thread_id) for s in env.tg.sent] == [("⏰ лаба", BOT_THREAD)]
    assert await reminders.upcoming(env.ctx) == []


# --- a list from the plan: the model names the lines, the code draws them ----------

def _numbers(content, *titles):
    """The numbers the plan gives the lines with these titles («- #3 сб, 17 окт 10:00 (завтра): статистика …»)."""
    import re

    line = re.compile(r"^- #(\d+) [^:]+(?::\d\d[^:]*)?: (.+?)(?: \(\w+\))?(?: · \w+)?$", re.MULTILINE)
    found = {m[2]: int(m[1]) for m in line.finditer(content)}
    return [found[t] for t in titles]


async def _item(env, title, day, start=None, end=None, *, kind=ItemType.EVENT, **meta):
    timed = start is not None
    await env.ctx.items.insert(Item(
        type=kind, title=title, topic="itmo", status=ItemStatus.ACTIVE, all_day=not timed,
        start_at=datetime.combine(day, start or time(), tzinfo=MSK),
        end_at=datetime.combine(day, end, tzinfo=MSK) if end else None, meta=meta))


async def test_mockup_3_tomorrow_in_a_day_block(env):
    tomorrow = date(2026, 10, 17)
    await _item(env, "статистика", tomorrow, time(10), time(11, 30), place="ауд. 1234")
    await _item(env, "python", tomorrow, time(12), time(13, 30))
    await _item(env, "дз вычгем", tomorrow, time(23, 59), kind=ItemType.DEADLINE)
    await _item(env, "курсач", date(2026, 10, 30), kind=ItemType.DEADLINE)
    env.llm.responses["assistant"] = lambda content: {
        "text": "Две пары и один дедлайн.", "refs": _numbers(content, "дз вычгем", "python", "статистика")}
    await feed(env, "что у меня завтра")
    assert env.tg.sent[-1].text == ("Две пары и один дедлайн.\n\n"
                                    "🗓 <b>Завтра</b> · сб, 17 окт\n"
                                    "<code>10:00–11:30</code> статистика · ауд. 1234\n"
                                    "<code>12:00–13:30</code> python\n"
                                    "📌 дз вычгем <i>· до 23:59</i>")


@pytest.mark.parametrize("promise", ["Принято, добавлю, что это по Общему языкознанию (YAZ).",
                                     "Принято, перекладываю в ITMO: это дз по YAZ.", "Допишу предмет.",
                                     "Ок, перенесу в itmo.", "Сейчас поправлю дату.", "Дописал предмет."])
@pytest.mark.nonprod(plan_source="pin")
async def test_a_promised_edit_without_an_action_is_not_sent_either(env, promise):
    """«добавлю» and «перекладываю» are not sent when nothing changes."""
    env.llm.responses["assistant"] = lambda content: {"text": promise}
    await feed(env, "допиши предмет: яз", msg_id=213)
    assert env.tg.sent[-1].text == assistant.NOT_DONE


@pytest.mark.parametrize("honest", ["Не добавлю: это уже в плане.", "Добавить предмет?", "Перенести в itmo?"])
async def test_a_refusal_or_a_question_is_not_a_promise(env, honest):
    env.llm.responses["assistant"] = lambda content: {"text": honest}
    await feed(env, "допиши предмет: яз", msg_id=214)
    assert assistant.NOT_DONE not in env.tg.sent[-1].text


async def test_history_keeps_what_was_sent_not_the_models_words(env):
    """The next turn's model sees «Не нашёл в плане…», as the person did, not its own «перекладываю»."""
    env.llm.responses["assistant"] = lambda content: {"text": "Принято, перекладываю.", "action": "move",
                                                      "action_arg": "itmo: вторая работа"}
    await feed(env, "добавь это в itmo", msg_id=215)
    sent = env.tg.sent[-1].text
    assert sent.startswith("Не нашёл в плане")
    turns = await env.ctx.turns.recent(CHAT, BOT_THREAD, env.ctx.clock.now() - assistant.HISTORY_WINDOW, 6)
    assert turns[-1] == ("assistant", sent.replace("&quot;", '"').replace("&#x27;", "'"))


async def test_plan_lines_name_their_topic(env):
    """Without the topic the model may say an itmo item is not in itmo."""
    await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title="дз 2", topic="itmo", status=ItemStatus.ACTIVE,
                                    start_at=datetime.combine(date(2026, 10, 22), time(23, 59), tzinfo=MSK)))
    await feed(env, "почему не в итмо", msg_id=216)
    assert "дз 2 (дедлайн) · itmo" in contents(env)[-1]


async def test_mockup_4_deadlines_in_a_date_column(env):
    for title, day in (("дз вычгем", 20), ("лаба 3 по python", 22), ("стата-лаба 2", 29)):
        await _item(env, title, date(2026, 10, day), kind=ItemType.DEADLINE)
    env.llm.responses["assistant"] = lambda content: {
        "text": "Три дедлайна, два на этой неделе.", "refs": _numbers(content, "стата-лаба 2", "дз вычгем",
                                                                        "лаба 3 по python") + [404]}
    await feed(env, "какие дедлайны до конца месяца")
    assert env.tg.sent[-1].text == ("Три дедлайна, два на этой неделе.\n\n"
                                    "<code>вт 20</code> дз вычгем <i>· через 4 дня</i>\n"
                                    "<code>чт 22</code> лаба 3 по python <i>· через 6 дней</i>\n"
                                    "<code>чт 29</code> стата-лаба 2")
    turns = await env.ctx.turns.recent(CHAT, BOT_THREAD, env.ctx.clock.now() - assistant.HISTORY_WINDOW, 6)
    assert turns[-1] == ("assistant", "Три дедлайна, два на этой неделе.\n\nвт 20 дз вычгем · через 4 дня\n"
                                      "чт 22 лаба 3 по python · через 6 дней\nчт 29 стата-лаба 2")  # what he saw


async def test_prose_has_no_refs_and_stays_as_it_was(env):
    await _item(env, "дз вычгем", date(2026, 10, 20), kind=ItemType.DEADLINE)
    env.llm.responses["assistant"] = lambda content: {"text": "Успеешь, если начнёшь с дз.", "refs": []}
    await feed(env, "как думаешь, успею всё до пятницы?")
    assert env.tg.sent[-1].text == "Успеешь, если начнёшь с дз."
    env.llm.responses["assistant"] = lambda content: {"text": "", "refs": [999]}
    await feed(env, "что там?")
    assert env.tg.sent[-1].text == "хм, модель промолчала. переформулируй?"  # unknown numbers are no answer


async def test_refs_with_an_action_keep_the_yes_button(env):
    await _item(env, "дз вычгем", date(2026, 10, 20), kind=ItemType.DEADLINE)
    env.llm.responses["assistant"] = lambda content: {
        "text": "Закрыть?", "refs": _numbers(content, "дз вычгем"), "action": "done", "action_arg": "дз вычгем"}
    await feed(env, "дз вычгем сделал")
    sent = env.tg.sent[-1]
    assert sent.kb is not None and "дз вычгем" in sent.text


async def test_the_plan_lines_are_numbered_in_the_prompt(env):
    await _item(env, "дз вычгем", date(2026, 10, 20), kind=ItemType.DEADLINE)
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="почитать про raft", topic="me",
                                    status=ItemStatus.ACTIVE))
    await feed(env, "что висит")
    (content,) = contents(env)
    assert "- #1 вт, 20 окт (через 4 дн.): дз вычгем (дедлайн)" in content
    assert "Задачи без даты:\n- #2 без даты: почитать про raft" in content
    assert "refs" in env.llm.requests[-1].system


async def test_a_long_text_with_refs_still_fits_one_message(env):
    for day in range(17, 31):
        await _item(env, f"дедлайн номер {day} с длинным названием, чтобы строка была подлиннее",
                    date(2026, 10, day), kind=ItemType.DEADLINE)
    env.llm.responses["assistant"] = lambda content: {"text": "слово " * 1500, "refs": list(range(1, 20))}
    await feed(env, "какие дедлайны")
    text = env.tg.sent[-1].text
    assert len(text) <= 4096 and "дедлайн номер 29" in text and text.count("слово") < 300


async def test_a_class_link_takes_the_url_from_his_message_only_and_shows_it(env):
    """A URL from the model's action_arg is not his; the «Да» card shows the URL itself."""
    zoom = "https://us02web.zoom.us/j/444555666?pwd=fakeFAKE"  # made up
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="Общее языкознание (лекция)", status=ItemStatus.ACTIVE,
                                    topic="itmo", start_at=datetime(2026, 10, 19, 10, 0, tzinfo=MSK),
                                    meta={"source": "myitmo:7:2026-10-19", "schedule_key": "myitmo"}))
    env.llm.responses["assistant"] = lambda content: {
        "text": "Запомнил.", "action": "remember",
        "action_arg": f"на лекцию по общему языкознанию ссылка {zoom}"}
    await feed(env, "запомни: у лекции по общему языкознанию постоянная ссылка")
    assert "ссылка для" not in env.tg.sent[-1].text  # no URL in what he wrote: a plain fact, not a link rule

    env.llm.responses["assistant"] = lambda content: {"text": "Запомнил.", "action": "remember",
                                                      "action_arg": "ссылка на лекцию по общему языкознанию"}
    await feed(env, f"запомни ссылку на лекцию по общему языкознанию {zoom}")
    assert zoom.split("?")[0] in env.tg.sent[-1].text


# --- the assistant never claims an edit it did not make -------------------------------------------------

@pytest.mark.nonprod(plan_source="pin")
async def test_a_claimed_edit_without_an_action_is_not_sent(env):
    env.llm.responses["assistant"] = lambda content: {"text": "Готово, саммари отредачил."}
    await feed(env, "обнови саммари", msg_id=210)
    (sent,) = env.tg.sent
    assert "отредачил" not in sent.text and assistant.NOT_DONE in sent.text


@pytest.mark.parametrize("claim", ["Поправил закреп.", "Обновил саммари и подправил даты.", "Внёс в план.",
                                   "Принял. Дополнил список."])
@pytest.mark.nonprod(plan_source="pin")
async def test_other_claimed_edits_are_not_sent_either(env, claim):
    env.llm.responses["assistant"] = lambda content: {"text": claim}
    await feed(env, "поправь саммари", msg_id=211)
    assert env.tg.sent[-1].text == assistant.NOT_DONE


@pytest.mark.parametrize("honest", ["Ты уже записал это вчера, в плане есть.", "Ты же отредачил закреп сам?",
                                    "Я записал это в план, как ты думаешь?",
                                    "Я записал дз до 24.11, верно?", "Закреп правишь ты, я не отредачил его.",
                                    "В плане «дз отредачил до пятницы» нет, смотри ниже."])
async def test_an_honest_or_asking_answer_is_not_replaced(env, honest):
    env.llm.responses["assistant"] = lambda content: {"text": honest}
    await feed(env, "что с саммари", msg_id=212)
    assert assistant.NOT_DONE not in env.tg.sent[-1].text


async def test_a_deadline_past_the_window_is_in_the_plan_the_model_sees(env):
    """A deadline 23 days away, past PLAN_DAYS, is still in the snapshot."""
    await _item(env, "написать по практике", date(2026, 11, 8), kind=ItemType.DEADLINE)  # today + 23
    assert "написать по практике" in await assistant.plan_text(env.ctx)


async def test_a_later_item_is_numbered_and_picked(env):
    await _item(env, "написать по практике", date(2026, 11, 8), kind=ItemType.DEADLINE)
    await _item(env, "пара далеко", date(2026, 11, 9), time(9, 0), time(10, 30), schedule_key="x")
    picks: dict = {}
    text = await assistant.plan_text(env.ctx, picks=picks)
    assert "Позже" in text and "пара далеко" not in text
    n = _numbers(text, "написать по практике")[0]
    assert picks[n].item.title == "написать по практике"
