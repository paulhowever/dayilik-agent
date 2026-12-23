"""A guest's /settings: his morning, his deadlines and his quiet hours, nothing
else; a change moves his own jobs on the process's scheduler at once (the owner's stay where they were), and his
next morning comes at the new time, held while his new quiet hours last. Through the production dispatcher."""


from planner.features import load_features
from planner.models import Item, ItemStatus, ItemType
from tests.integration.harness import Live
from tests.integration.test_guest_edges import UID, admit, answer, guest_live


def fires(live: Live, job_id: str) -> str:
    """The trigger the process's scheduler holds for that job (a guest's jobs are «<uid>:<job>»)."""
    return str(live.ctx.scheduler.sched.get_job(job_id).trigger)


async def test_one_setting_of_his_is_told_in_his_words_and_the_owners_as_it_was(make_live, tmp_path):
    """«/settings morning_time» with no value: what it is, its default and how to change it, with no «бот» in it; the
    owner's /settings texts are the ones they were (HTML: he reads «morning_time = "10:00"»)."""
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await admit(live, UID)
    assert await answer(live, UID, "/settings morning_time") == (
        "morning_time = 10:00 — утренний план\n<i>по умолчанию 10:00; поменять: /settings morning_time 09:00</i>")
    assert await answer(live, UID, "/settings deadlines_time") == (
        "deadlines_time = 10:05 — напоминания о сроках, в своё время: утро его не сдвигает\n"
        "<i>по умолчанию 10:05; поменять: /settings deadlines_time 09:05</i>")
    assert await answer(live, UID, "/settings quiet_hours") == (
        "quiet_hours = 23:30-08:00 — тихие часы: в них бот молчит, сообщения придут после\n"
        "<i>по умолчанию 23:30-08:00; поменять: /settings quiet_hours 00:00-08:00</i>")

    mark = live.api.mark()
    await live.say("/settings morning_time")
    await live.say("/settings morning_time 09:30")
    await live.say("/settings morning_time 25:99")
    assert live.api.texts(since=mark) == [
        "morning_time = &quot;10:00&quot;\n<i>по умолчанию: &quot;10:00&quot; — утренний план в «бот», ЧЧ:ММ</i>",
        "morning_time = &quot;09:30&quot;",
        "Не сохранил morning_time: формат: 08:30, sun 18:00 или mon,thu 09:00"]


async def test_his_setting_asked_in_the_chat_is_said_in_his_words(make_live, tmp_path):
    """«утро в 8:30» in his chat: «Поменять? утро — в 08:30» with «Да», and «Да» says «утро теперь в 08:30» — never
    «настройка morning_time = "08:30"»; pressed again for the same value it says so and changes nothing. A weekly
    time of the owner's kind is no morning of his. The owner's proposal and «Да» are as they were."""
    from tests.integration.harness import buttons, private, says

    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    gpt = live.guest_gpt[UID]

    async def proposed(text: str, arg: str):
        gpt.on("assistant", says("Предлагаю поменять.", action="setting", action_arg=arg))
        mark = live.api.mark()
        await live.say(text, chat=private(UID), thread=None, user=UID, name="Гость")
        (sent,) = live.api.sends(chat=UID, since=mark)
        return sent

    sent = await proposed("утро в 8:30", "morning_time 08:30")
    assert sent.text.split("\n\n")[0] == "<b>Поменять?</b> утро — в 08:30" and len(buttons(sent)) == 2
    mark = live.api.mark()
    await live.press(buttons(sent)[0], under=live.api.msg_id(sent), chat=private(UID), thread=None, user=UID,
                     text="Поменять? утро — в 08:30")
    (edit,) = live.api.edits(since=mark)
    assert edit.text.endswith("\n✅ <i>утро теперь в 08:30</i>") and await guest.kv.get("morning_time") == "08:30"

    sent = await proposed("утро в 8:30", "morning_time 08:30")
    mark = live.api.mark()
    await live.press(buttons(sent)[0], under=live.api.msg_id(sent), chat=private(UID), thread=None, user=UID,
                     text="Поменять? утро — в 08:30")
    (edit,) = live.api.edits(since=mark)
    assert edit.text.endswith("\n<i>утро и так в 08:30</i>")

    sent = await proposed("тихие часы с полуночи до девяти", "quiet_hours 00:00-09:00")
    assert sent.text.split("\n\n")[0] == "<b>Поменять?</b> тихие часы — 00:00-09:00"

    sent = await proposed("тихие часы с 22 до 22", "quiet_hours 22:00-22:00")  # the rule refuses it: no «Да» at all
    assert buttons(sent) == [] and await guest.kv.get("quiet_hours") == "23:30-08:00"

    sent = await proposed("утро по воскресеньям в 18", "morning_time sun 18:00")
    assert (sent.text.split("\n\n")[0], buttons(sent)) == ("Не поменял: время в формате 08:30.", [])
    assert await guest.kv.get("morning_time") == "08:30"

    live.gpt.on("assistant", says("Предлагаю поменять.", action="setting", action_arg="morning_time 09:30"))
    mark = live.api.mark()
    await live.say("утро в 9:30")
    (sent,) = live.api.sends(since=mark)
    assert sent.text == "<b>Сделать?</b> настройка morning_time = &quot;09:30&quot;"
    mark = live.api.mark()
    await live.press(buttons(sent)[0], under=live.api.msg_id(sent))
    (edit,) = live.api.edits(since=mark)
    assert edit.text.endswith("\n✅ <i>morning_time = &quot;09:30&quot;</i>")


async def test_call_me_by_a_name_in_the_chat_changes_the_first_line_of_his_morning(make_live, tmp_path):
    """«зови меня Аня» → «Поменять? зову тебя — Аня» → «Да» → his morning's head says the name; «не зови по
    имени» takes it out again. The owner's morning has no name unless he asks for one himself."""
    from planner.features.proactive.morning import build_morning
    from tests.integration.harness import buttons, private, says

    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    await guest.items.insert(Item(type=ItemType.TASK, title="сдать отчёт", topic="summary", all_day=True,
                                  status=ItemStatus.ACTIVE, start_at=live.clock.now()))

    async def head() -> str:
        return (await build_morning(guest, live.clock.today()) or "").split("\n")[0]

    async def asked(text: str, arg: str, question: str) -> str:
        live.guest_gpt[UID].on("assistant", says("Предлагаю поменять.", action="setting", action_arg=arg))
        mark = live.api.mark()
        await live.say(text, chat=private(UID), thread=None, user=UID, name="Гость")
        (sent,) = live.api.sends(chat=UID, since=mark)
        assert sent.text.split("\n\n")[0] == question
        mark = live.api.mark()
        await live.press(buttons(sent)[0], under=live.api.msg_id(sent), chat=private(UID), thread=None, user=UID,
                         text=question)
        (edit,) = live.api.edits(since=mark)
        return edit.text.split("\n")[-1]

    assert (await head()).startswith("☀️ <b>Гость, план на ")  # his Telegram name since «Согласен»
    said = await asked("зови меня Аня", "call_name Аня", "<b>Поменять?</b> зову тебя — Аня")
    assert said == "✅ <i>зову тебя теперь Аня</i>" and await guest.kv.get("call_name") == "Аня"
    assert (await head()).startswith("☀️ <b>Аня, план на ")
    said = await asked("не зови меня по имени", "call_name off", "<b>Поменять?</b> зову тебя — без имени")
    assert said == "✅ <i>зову тебя теперь без имени</i>" and (await head()).startswith("☀️ <b>План на ")
    assert not await live.ctx.kv.get("call_name")  # the owner's base
