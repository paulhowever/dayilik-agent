"""After «Согласен»: one welcome with «Начать · 2 вопроса», then the two questions
(rates and crypto, the morning's time) in one message edited in place — no study question (the owner adds
groupmates himself) — the answers pile up above as lines,
the last edit is the summary and the invitation to the first deed. «Пропустить» on each; the step is in his own base;
a guest from before it, the owner: nothing. Through the production dispatcher with a guest's production features."""

import asyncio

import pytest

from planner.features.study.snapshot import refresh
from planner.features.study import StudyFeature
from planner.models import Item, ItemStatus, ItemType
from planner.services import access as acc
from planner.services.access import decisions, wizard
from tests.fakes import CHAT, OWNER, StudyHost, live_env, telegram_error
from tests.test_access import (
    UID, UID2, Welcome, buttons, full_help, let_in, make_access, press, said, say, started, stopped, texts, to)
from tests.test_capture import news
from tests.test_study import lesson

# The chat wizard is not reached any more (the setup is «Твоё утро» in the app, tests/test_setup_in_app.py);
# these tests drive its machine while it is still in the code.
pytestmark = pytest.mark.skip(reason="the chat wizard is reached no more; its removal is the next step")

BEGIN = "wiz:begin:go"
STUDY, MARKETS, MORNING = "wiz:study:", "wiz:markets:", "wiz:morning:"
SKIP = "skip"
WORDS = "Поменять — словами: «утро в 8»."
APP = "Поменять — кнопка «daylik» внизу или словами: «утро в 8»."
INVITE = "Теперь кинь первое дело или фото расписания."
HELLO = decisions.WELCOME.replace("{time}", "10:00")


@pytest.fixture(autouse=True)
def two_questions(monkeypatch):
    """The state machine on the two questions it was built with: the name and «Чем занимаешься» before them
    are tests/test_access_about.py's."""
    every = wizard.questions

    async def old(ctx):
        return [q for q in await every(ctx) if q.key not in ("name", "occupation")]

    monkeypatch.setattr(wizard, "questions", old)


@pytest.fixture
async def env(db, clock, tmp_path):
    """The owner's instance with the group's study layer, every guest with a guest's production features."""
    e = await started(await live_env(db, clock, data_dir=str(tmp_path), features=[StudyHost(), StudyFeature()]))
    await lesson(e.ctx, "статистика")
    await refresh(e.ctx)
    await make_access(e, tmp_path)
    yield e
    await stopped(e)


def questions(e, uid=UID):
    """The wizard's messages sent to him (not its edits): each is a new message in his chat."""
    return [m for m in to(e, uid) if any(b.startswith((STUDY, MARKETS, MORNING)) for b in buttons(m))]


def edits(e, uid=UID):
    """The wizard's edits in his chat (not his consent turning into «✅ согласен»)."""
    return [m for m in e.session.named("EditMessageText") if m.chat_id == uid and not m.text.endswith("✅ согласен")]


async def begun(e, uid=UID):
    t = await let_in(e, uid)
    await press(e, uid, BEGIN)
    return t


async def restarted(e, uid=UID):
    """His context closed and opened again, as a deploy does: the resume steps run."""
    await e.ctx.tenants.remove(uid)
    ctx = await e.access._start_or_report(uid)
    await e.access._resume(ctx)
    return ctx


async def test_two_messages_between_consent_and_the_invitation_the_questions_edit_one(env):
    t = await let_in(env)
    consent = texts(env, UID).index(said(acc.LET_IN_NO_APP))  # the short «пустили» is the record
    hello = to(env, UID)[-1]
    assert hello.caption == HELLO and buttons(hello) == [BEGIN]
    assert [b.text for row in hello.reply_markup.inline_keyboard for b in row] == ["Начать · 2 вопроса"]
    assert questions(env) == []  # the questions wait for «Начать»

    await press(env, UID, BEGIN)
    (first,) = questions(env)
    assert first.text == "1 из 2. Курсы и крипта в утре?"
    assert buttons(first) == [MARKETS + "yes", MARKETS + "no", MARKETS + SKIP]

    await press(env, UID, MARKETS + "yes")
    assert edits(env)[-1].text == "Курсы в утре: да\n\n2 из 2. Во сколько присылать план дня?"
    assert await t.kv.get("markets_on") is True and await t.kv.get("market_morning") is True
    assert buttons(edits(env)[-1]) == [MORNING + "08", MORNING + "09", MORNING + "10", MORNING + SKIP]

    await press(env, UID, MORNING + "08")
    summary = edits(env)[-1]
    assert summary.text == f"Настроил: курсы в утре · утро в 08:00.\n{WORDS}\n\n{INVITE}"
    assert summary.reply_markup is None
    assert await t.kv.get("morning_time") == "08:00" and await t.kv.get("deadlines_time") == "08:05"
    assert len(to(env, UID)) - consent - 1 == 2  # the welcome and the wizard: nothing else came
    assert await env.ctx.kv.get("morning_time") == "10:00"  # the owner's stays
    assert "⚙️" not in hello.caption and not any("⚙️" in m.text for m in edits(env))  # the app has no address
    assert not [b for m in to(env, UID) + edits(env) for b in buttons(m) if b.startswith((STUDY, "st:"))]
    assert not await t.kv.has("study_group")

    await say(env, UID, "/undo")  # one answer, one /undo: both times go back
    assert await t.kv.get("morning_time") == "10:00" and await t.kv.get("deadlines_time") == "10:05"
    await say(env, UID, "/undo")
    assert not await t.kv.get("markets_on")


async def test_with_the_apps_address_the_summary_names_the_settings_button(env, monkeypatch):
    async def url(_settings, _transport=None):
        return "https://app.example"

    monkeypatch.setattr("planner.webapp.menu.current_url", url)
    await begun(env)
    for key in (MARKETS, MORNING):
        await press(env, UID, key + SKIP)
    assert edits(env)[-1].text == f"Оставил всё как было.\n{APP}\n\n{INVITE}"


async def test_skipping_both_changes_nothing_and_ends_with_the_invitation(env):
    t = await begun(env)
    before = {k: v for k, v in (await t.kv.all()).items() if not k.startswith("state:")}
    await press(env, UID, MARKETS + SKIP)
    assert edits(env)[-1].text == "2 из 2. Во сколько присылать план дня?"  # a skip leaves no line
    await press(env, UID, MORNING + SKIP)
    assert {k: v for k, v in (await t.kv.all()).items() if not k.startswith("state:")} == before
    assert edits(env)[-1].text == f"Оставил всё как было.\n{WORDS}\n\n{INVITE}"
    assert len(questions(env)) == 1


async def test_an_undo_in_the_middle_takes_its_line_out_of_the_message_and_the_summary(env):
    """The lines are what is in his base, not what he once pressed."""
    t = await begun(env)
    await press(env, UID, MARKETS + "yes")
    assert edits(env)[-1].text == "Курсы в утре: да\n\n2 из 2. Во сколько присылать план дня?"
    await say(env, UID, "/undo")
    assert not await t.kv.get("markets_on")
    await press(env, UID, MORNING + SKIP)
    assert edits(env)[-1].text == f"Оставил всё как было.\n{WORDS}\n\n{INVITE}"


async def test_the_welcome_and_each_question_stay_short(env):
    """Little text: two short paragraphs, then questions of one line each."""
    await begun(env)
    hello = to(env, UID)[-2].caption
    assert len(hello) <= 280 and hello.count("\n\n") == 1
    assert all(len(q.text) < 120 for q in await wizard.questions(env.ctx.tenants.get(UID)))


async def test_no_to_markets_writes_nothing(env):
    t = await begun(env)
    await press(env, UID, MARKETS + "no")
    assert not await t.kv.has("study_group") and not await t.kv.has("markets_on")
    assert edits(env)[-1].text.startswith("Курсы в утре: нет\n\n2 из 2.")
    assert buttons(edits(env)[-1])[0] == MORNING + "08"


async def test_a_second_tap_a_forged_choice_and_a_step_to_come_change_nothing(env):
    t = await begun(env)
    n, m = len(to(env, UID)), len(edits(env))
    for data in (BEGIN, "wiz:begin:x", STUDY + "group", STUDY + "skip", MORNING + "08", MARKETS + "maybe", "wiz:",
                 "wiz:nope:yes"):
        await press(env, UID, data)
    assert len(to(env, UID)) == n and len(edits(env)) == m and not await t.kv.get("study_group")
    assert await t.kv.get("morning_time") == "10:00" and await t.kv.get(wizard.WIZARD) == "markets"


async def test_one_guests_step_never_touches_anothers(env):
    one = await begun(env, UID)
    two = await begun(env, UID2)
    await press(env, UID, MARKETS + "yes")
    assert await one.kv.get(wizard.WIZARD) == "morning" and await two.kv.get(wizard.WIZARD) == "markets"
    assert len(questions(env, UID2)) == 1 and edits(env, UID2) == [] and not await two.kv.get("markets_on")
    await press(env, UID2, MARKETS + "no")
    assert await one.kv.get(wizard.WIZARD) == "morning" and len(edits(env, UID)) == 1


async def test_a_deed_before_begin_gets_its_receipt_and_the_button_stays(env):
    t = await let_in(env)
    t.llm.responses["assistant"] = news(topic="summary", lines="сдать лабу до 20.10")
    await say(env, UID, "надо сдать лабу до 20.10")
    assert any("📌" in x for x in texts(env, UID)) and questions(env) == []
    assert edits(env) == [] and await t.kv.get(wizard.WIZARD) == wizard.BEGIN  # the welcome and its button stay
    await press(env, UID, BEGIN)
    assert buttons(questions(env)[-1])[0] == MARKETS + "yes"


async def test_a_restart_goes_on_from_the_saved_step_without_asking_twice(env):
    await begun(env)
    await press(env, UID, MARKETS + "yes")
    n, m = len(to(env, UID)), len(edits(env))
    t = await restarted(env)
    assert len(to(env, UID)) == n and len(edits(env)) == m  # the question is on his screen: a deploy keeps it
    await press(env, UID, MORNING + "08")
    assert await t.kv.get("morning_time") == "08:00" and await t.kv.get(wizard.WIZARD) == wizard.DONE


async def test_a_restart_before_begin_sends_no_second_welcome(env):
    await let_in(env)
    n = len(to(env, UID))
    await restarted(env)
    assert len(to(env, UID)) == n


async def test_a_question_lost_in_a_crash_is_shown_after_the_restart_once_an_edit_is_silent(env, clock):
    t = await begun(env)
    await t.kv.set(wizard.WIZARD, "morning")  # stored, the process died before the edit went out
    clock.set(clock.now().replace(hour=4, minute=45))  # the deploy's hour is in his quiet hours
    await restarted(env)
    t = await restarted(env)
    assert [buttons(m)[0] for m in edits(env)] == [MORNING + "08"]  # an edit makes no sound: no wait for it
    clock.set(clock.now().replace(hour=8, minute=1))
    await t.notifier.flush_outbox()
    assert len(edits(env)) == 1 and len(questions(env)) == 1


async def test_the_first_question_lost_in_a_crash_waits_out_his_quiet_hours(env, clock):
    t = await let_in(env)
    await t.kv.set(wizard.WIZARD, "markets")  # «Начать» stored, the process died before the message went out
    clock.set(clock.now().replace(hour=4, minute=45))
    await restarted(env)
    t = await restarted(env)
    assert questions(env) == []  # a new message would ring in his quiet hours: it waits
    clock.set(clock.now().replace(hour=8, minute=1))
    await t.notifier.flush_outbox()
    await restarted(env)
    assert [buttons(q)[0] for q in questions(env)] == [MARKETS + "yes"]


async def test_a_guest_from_before_the_wizard_and_the_owner_get_none(env):
    t = await let_in(env)
    await t.kv.set(wizard.WIZARD, None)  # as a base of the old welcome: no step, never asked about study
    n = len(to(env, UID))
    t = await restarted(env)
    await press(env, UID, BEGIN)
    await press(env, UID, MARKETS + "yes")
    assert len(to(env, UID)) == n and edits(env) == [] and not await t.kv.get("markets_on")
    assert not await t.kv.has("study_group")  # nor asked nor joined at a start (the study question is gone)
    assert env.ctx.onboarding == [] and questions(env, OWNER) == [] and questions(env, CHAT) == []


async def test_a_guest_in_the_middle_of_the_old_wizard_goes_on_in_the_message_he_pressed(env):
    t = await begun(env)
    await t.kv.set(wizard.MSG, None)  # as a base of the old wizard: no id of the message
    await press(env, UID, MARKETS + "no")
    assert edits(env)[-1].text.startswith("Курсы в утре: нет\n\n2 из 2.") and len(questions(env)) == 1


async def test_a_wizard_finished_another_day_sends_no_extra_morning(env, clock):
    await begun(env)
    clock.set(clock.now().replace(day=18, hour=20))
    for key in (MARKETS, MORNING):
        await press(env, UID, key + SKIP)
    assert edits(env)[-1].text.endswith(INVITE)  # the plan is empty
    assert not [x for x in texts(env, UID) if x.startswith("☀️")]


async def test_without_steps_the_welcome_has_no_button_and_the_invitation_follows(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    stub = Welcome()
    await make_access(e, tmp_path, features=[stub])
    t = await let_in(e)
    assert stub.steps and texts(e, UID)[-2:] == [HELLO, INVITE]
    assert buttons(to(e, UID)[-2]) == [] and await t.kv.get(wizard.WIZARD) == wizard.DONE
    await stopped(e)


# --- /start of a guest already in; the map of commands is /help's ---

async def test_start_after_the_wizard_is_the_short_welcome_and_help_is_the_map(env):
    await begun(env)
    for key in (MARKETS, MORNING):
        await press(env, UID, key + SKIP)
    n = len(to(env, UID))
    await say(env, UID, "/start")
    assert texts(env, UID)[n:] == [acc.START] and "Готово" not in acc.START
    assert (await full_help(env, UID)).startswith("Что я делаю сам") and len(to(env, UID)) == n + 2


async def test_start_before_begin_is_one_message_and_the_button_still_works(env):
    """His repeat /start is one message, the welcome without «Готово»; «Начать» stays above."""
    await let_in(env)
    n = len(to(env, UID))
    await say(env, UID, "/start")
    assert texts(env, UID)[n:] == [acc.START] and HELLO.startswith("Готово") and "Готово" not in acc.START
    await press(env, UID, BEGIN)
    assert len(questions(env)) == 1


async def test_start_in_the_middle_of_the_wizard_shows_the_wizard_again_and_starts_no_second_one(env):
    t = await begun(env)
    await press(env, UID, MARKETS + "no")
    n = len(to(env, UID))
    await say(env, UID, "/start")
    again = to(env, UID)[-1]
    assert texts(env, UID)[n:] == [acc.START, again.text] and again.text.startswith("Курсы в утре: нет\n")
    assert buttons(again)[0] == MORNING + "08" and await t.kv.get(wizard.WIZARD) == "morning"
    await press(env, UID, MORNING + "08")  # one answer closes the step, whichever copy he pressed
    await press(env, UID, MORNING + "09")
    assert await t.kv.get(wizard.WIZARD) == wizard.DONE and await t.kv.get("morning_time") == "08:00"
    assert len(questions(env)) == 2


async def test_the_owners_start_is_his_help_as_before(env):
    for command in ("/start", "/help"):
        await say(env, OWNER, command)
    assert texts(env, OWNER)[0] == texts(env, OWNER)[1]  # the short map; «Все команды» — the list of before
    full = await full_help(env, OWNER)
    assert "/whoami" in full and "/users" in full


# --- a Telegram failure at any point never leaves him stuck ---

def too_old():
    return telegram_error("bad_request", "Bad Request: query is too old and response timeout expired")


def gone():
    return telegram_error("bad_request", "Bad Request: message to edit not found")


async def test_a_dead_spinner_on_a_first_question_still_brings_the_next(env):
    await begun(env)
    env.session.fail_next("AnswerCallbackQuery", too_old())
    await press(env, UID, MARKETS + "yes")
    assert "Курсы в утре: да" in edits(env)[-1].text and buttons(edits(env)[-1])[0] == MORNING + "08"


@pytest.mark.parametrize("deed", [False, True])
async def test_a_dead_spinner_on_the_last_question_still_brings_the_invitation_or_the_morning(env, deed):
    t = await begun(env)
    if deed:
        await t.items.insert(Item(type=ItemType.TASK, title="купить хлеб", topic="summary", all_day=True,
                                  status=ItemStatus.ACTIVE, start_at=t.clock.now()))
    await press(env, UID, MARKETS + SKIP)
    env.session.fail_next("AnswerCallbackQuery", too_old())
    await press(env, UID, MORNING + SKIP)
    last, summary = texts(env, UID)[-1], edits(env)[-1].text
    assert summary.startswith("Оставил всё как было.") and summary.endswith(INVITE) is (not deed)
    if deed:
        assert last.startswith("☀️") and "купить хлеб" in last


async def test_a_message_gone_from_his_chat_brings_a_new_one(env):
    await begun(env)
    env.session.fail_next("EditMessageText", gone())
    await press(env, UID, MARKETS + "no")
    assert [buttons(q)[0] for q in questions(env)] == [MARKETS + "yes", MORNING + "08"]
    await press(env, UID, MORNING + "08")
    assert edits(env)[-1].text.startswith("Настроил: утро в 08:00.\n")


async def test_a_repeat_tap_brings_a_lost_question_once(env):
    await let_in(env)
    env.session.fail_next("SendMessage", telegram_error("bad_request"))
    await press(env, UID, BEGIN)
    assert questions(env) == []  # lost
    for _ in range(2):
        await press(env, UID, BEGIN)
    assert [buttons(q)[0] for q in questions(env)] == [MARKETS + "yes"]


async def test_a_repeat_tap_on_the_last_question_brings_a_lost_summary_once(env):
    await begun(env)
    await press(env, UID, MARKETS + SKIP)
    env.session.fail_next("EditMessageText", gone())
    env.session.fail_next("SendMessage", telegram_error("bad_request"))
    for _ in range(3):
        await press(env, UID, MORNING + SKIP)
    shown = [m for m in edits(env) + to(env, UID) if (getattr(m, "text", None) or "").endswith(INVITE)]
    assert len(shown) == 1


@pytest.mark.parametrize("slow_call", ["EditMessageText", "SendMessage"])
async def test_a_double_tap_gives_one_question_while_telegram_is_slow(env, monkeypatch, slow_call):
    await let_in(env)
    send = env.session.make_request

    async def slow(bot, method, **kw):
        if type(method).__name__ == slow_call:  # the second tap comes in the middle of it
            await asyncio.sleep(0.1)
        return await send(bot, method, **kw)

    monkeypatch.setattr(env.session, "make_request", slow)
    await asyncio.gather(press(env, UID, BEGIN), press(env, UID, BEGIN))
    assert len(questions(env)) == 1
    await asyncio.gather(press(env, UID, MARKETS + "no"), press(env, UID, MARKETS + "no"))
    assert [buttons(m)[0] for m in edits(env)] == [MORNING + "08"]


async def test_a_process_dead_before_the_summary_shows_it_after_the_restart_once(env, clock):
    t = await begun(env)
    await t.kv.set(wizard.WIZARD, wizard.DONE)  # the last answer stored, then the process died
    clock.set(clock.now().replace(hour=4, minute=45))
    await restarted(env)
    t = await restarted(env)
    clock.set(clock.now().replace(hour=8, minute=1))
    await t.notifier.flush_outbox()
    await restarted(env)
    assert [m.text for m in edits(env)] == [f"Оставил всё как было.\n{WORDS}\n\n{INVITE}"]


async def test_a_first_morning_after_a_restart_waits_out_his_quiet_hours(env, clock):
    t = await begun(env)
    await t.items.insert(Item(type=ItemType.TASK, title="купить хлеб", topic="summary", all_day=True,
                              status=ItemStatus.ACTIVE, start_at=t.clock.now().replace(hour=12)))
    await t.kv.set(wizard.WIZARD, wizard.DONE)
    clock.set(clock.now().replace(hour=4, minute=45))
    await restarted(env)
    t = await restarted(env)
    assert not [x for x in texts(env, UID) if x.startswith("☀️")]
    clock.set(clock.now().replace(hour=8, minute=1))
    await t.notifier.flush_outbox()
    await restarted(env)
    assert len([x for x in texts(env, UID) if x.startswith("☀️")]) == 1


async def test_a_guest_with_deeds_for_other_days_gets_no_invitation_to_the_first_deed(env):
    t = await begun(env)
    await t.items.insert(Item(type=ItemType.TASK, title="без даты", topic="summary", status=ItemStatus.ACTIVE))
    for key in (MARKETS, MORNING):
        await press(env, UID, key + SKIP)
    assert edits(env)[-1].text == f"Оставил всё как было.\n{WORDS}"
    assert not any(INVITE in x for x in texts(env, UID))


# --- a guest on the study step at the deploy that removed it: never stuck ---

async def stuck_on_study(env):
    t = await begun(env)
    await t.kv.set(wizard.WIZARD, "study")  # his step before the deploy: «1 из 3. Учишься?» on his screen
    await t.kv.set(wizard.ASKED, "study")
    return t


@pytest.mark.parametrize("how", ["press", "start"])
async def test_a_guest_on_the_removed_study_step_gets_the_next_question(env, how):
    t = await stuck_on_study(env)
    before = len(edits(env)) + len(questions(env))
    if how == "press":
        await press(env, UID, STUDY + "group")  # the old question's button
    else:
        await say(env, UID, "/start")
    assert len(edits(env)) + len(questions(env)) == before + 1  # the next question, once
    shown = (edits(env) + questions(env))[-1]
    assert shown.text.startswith("1 из 2. Курсы и крипта в утре?") and buttons(shown)[0] == MARKETS + "yes"
    assert await t.kv.get(wizard.WIZARD) == "markets" and not await t.kv.has("study_group")
    await press(env, UID, MARKETS + SKIP)
    await press(env, UID, MORNING + SKIP)
    assert edits(env)[-1].text == f"Оставил всё как было.\n{WORDS}\n\n{INVITE}"


async def test_with_no_question_left_the_removed_step_ends_in_the_summary(env, monkeypatch):
    t = await stuck_on_study(env)

    async def none(_ctx):
        return []

    monkeypatch.setattr(wizard, "questions", none)
    await press(env, UID, STUDY + "no")
    assert await t.kv.get(wizard.WIZARD) == wizard.DONE
    assert texts(env, UID)[-1] == INVITE or edits(env)[-1].text.endswith(INVITE)
