"""A guest's private chat has no forum: his
news goes to summary, or to itmo too once he joined the group's study layer (the capture_roles hook of
features/study), and nowhere else — the model's topic, the parse's guess or a move outside his roles is summary.

A guest here is built the way app.py builds one (test_guest_edges.guest_live: the production features of a guest, his
own base and scripted model). The owner's prompts stay byte for byte."""

import pytest
import re
from datetime import timedelta

from planner.features import load_features
from planner.models import Item, ItemStatus, ItemType
from planner.services import capture, chat_actions
from planner.topics import PLAN_ROLES
from tests.integration.harness import news, private, says
from tests.integration.test_guest_edges import UID, admit, guest_live, say_as


async def guest_of(make_live, tmp_path, *, joined: bool = False):
    """The owner with every feature, one guest admitted; joined: he said «Да» to the group's study layer."""
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    if joined:
        await guest.kv.set("study_group", True)
    return live, guest


def last_request(gpt, task: str = "assistant"):
    return [r for r in gpt.llm.requests if r.task == task][-1]


def topics_named(text: str) -> set[str]:
    """The plan topics a text names as words (my.itmo is the owner's site, not a topic: counted apart)."""
    return {r for r in PLAN_ROLES if re.search(rf"(?<![\w.]){r}(?!\w)", text)}


def choices(system: str) -> str:
    """The parts of the system prompt where the model picks a topic: the actions (move) and the capture."""
    return "\n\n".join(p for p in system.split("\n\n") if p.startswith(("Действия", "Запись в план")))


async def test_guest_capture_roles(make_live, tmp_path):
    live, guest = await guest_of(make_live, tmp_path)
    gpt = live.guest_gpt[UID]

    # without study: his capture part offers no topic but summary, and the system prompt names no other
    gpt.on("assistant", news("сходить в спортзал", topic="gym"))
    await say_as(live, UID, "в пт сходить в спортзал")
    system = last_request(gpt).system
    assert capture.prompt_part(("summary",)) in system and capture.prompt_part() not in system
    assert topics_named(choices(system)) == {"summary"} and "my.itmo" not in system
    # the model's gym is his summary, and so is the parse's guess
    (item,) = await guest.items.open_items()
    assert (item.title, item.topic) == ("сходить в спортзал", "summary")

    gpt.llm.rules = {"тренировка": {"topic_guess": "gym"}}
    gpt.on("assistant", news("тренировка в сб", topic="summary"))
    await say_as(live, UID, "тренировка в сб")
    assert {i.topic for i in await guest.items.open_items()} == {"summary"}  # no gym for a training either
    assert "gym" not in last_request(gpt, "parse").system

    # a groupmate who joined: summary and itmo, nothing else; a study deed goes to itmo
    await guest.kv.set("study_group", True)
    gpt.on("assistant", news("лаба по стате до пт", topic="itmo"))
    await say_as(live, UID, "лаба по стате до пт")
    system = last_request(gpt).system
    assert capture.prompt_part(("summary", "itmo")) in system
    assert topics_named(choices(system)) == {"summary", "itmo"} and "my.itmo" not in system
    assert {i.title: i.topic for i in await guest.items.open_items()}["лаба по стате до пт"] == "itmo"

    # the owner's capture part and roles are what they were
    assert capture.prompt_part() == capture.prompt_part(PLAN_ROLES)
    live.gpt.on("assistant", news("сходить в спортзал", topic="gym"))
    await live.say("в пт сходить в спортзал")
    assert {i.title: i.topic for i in await live.ctx.items.open_items()}["сходить в спортзал"] == "gym"
    assert capture.prompt_part() in last_request(live.gpt).system


async def test_work_text_is_task_in_dm(make_live, tmp_path):
    """Work is no topic of his, so «доделать отчёт для работы» is a deed in his plan, not a note."""
    live, guest = await guest_of(make_live, tmp_path)
    gpt = live.guest_gpt[UID]
    gpt.on("assistant", news("доделать отчёт", topic="work"))
    mark = live.api.mark()
    await say_as(live, UID, "доделать отчёт для работы")
    (item,) = await guest.items.open_items()
    assert (item.type, item.topic, item.title) == (ItemType.TASK, "summary", "доделать отчёт")
    assert live.api.texts(chat=UID, since=mark)[0].startswith("📌 доделать отчёт")

    # the owner's work topic keeps its rule: undated there is a note (the whole message)
    live.gpt.on("assistant", news("доделать отчёт", topic="work"))
    await live.say("доделать отчёт для работы")
    (mine,) = [i for i in await live.ctx.items.open_items() if "отчёт" in i.title]
    assert (mine.type, mine.topic, mine.title) == (ItemType.NOTE, "work", "доделать отчёт для работы")


async def test_idea_is_note_in_dm(make_live, tmp_path):
    """«идея: курс по питону» is a note by its meaning — the parse's type — not by a topic: in his chat
    an undated note stays a note in summary (the owner's summary makes it a task: his notes live in it, work, me),
    and the chat model sees it among his notes, without a topic."""
    live, guest = await guest_of(make_live, tmp_path)
    gpt = live.guest_gpt[UID]
    gpt.llm.rules = {"идея": {"type": "note"}, "мысль": {"type": "note", "date": "2026-10-19"}}
    gpt.on("assistant", news("идея: курс по питону"))
    mark = live.api.mark()
    await say_as(live, UID, "идея: курс по питону")
    (item,) = await guest.items.open_items()
    assert (item.type, item.topic, item.title) == (ItemType.NOTE, "summary", "идея: курс по питону")
    assert live.api.texts(chat=UID, since=mark)[0].startswith("📝 заметка: «идея: курс по питону»")

    # the model's old habit (a note topic of the owner's) is the same note in summary; a «note» with a day is a deed
    gpt.on("assistant", news("идея: бот для учёта книг", topic="me"))
    await say_as(live, UID, "идея: бот для учёта книг")
    gpt.on("assistant", news("мысль: в пн обсудить курс с Колей"))
    await say_as(live, UID, "мысль: в пн обсудить курс с Колей")
    kinds = {i.title: (i.type, i.topic) for i in await guest.items.open_items()}
    assert kinds["идея: бот для учёта книг"] == (ItemType.NOTE, "summary")
    assert kinds["мысль: в пн обсудить курс с Колей"] == (ItemType.TASK, "summary")

    # «развей идею»: his notes are in what the chat model reads, with their day and no topic
    gpt.on("assistant", says("Начни с плана курса."))
    await say_as(live, UID, "развей идею про курс")
    content = last_request(gpt).content
    assert "Его последние заметки:\n- [16.10] идея: бот для учёта книг\n- [16.10] идея: курс по питону" in content

    # the owner's summary: a note there is a deed, as before
    live.llm.rules = {"идея": {"type": "note"}}
    live.gpt.on("assistant", news("идея: курс по питону"))
    await live.say("идея: курс по питону")
    (mine,) = [i for i in await live.ctx.items.open_items() if "питону" in i.title]
    assert (mine.type, mine.topic) == (ItemType.TASK, "summary")


OWNER_NOT_DONE = ("Этого я не делал: сам план не меняю. Перенести пункт — ответь на его квитанцию «в itmo» или «без "
                  "даты», или напиши «перенеси … в itmo» и нажми «Да»; убрать записанное — «Не то» под квитанцией. "
                  "Закреп с планом правишь ты сам.")


@pytest.mark.nonprod(plan_source="pin")
async def test_not_done_text_dm(make_live, tmp_path):
    """«запиши в план» with no news, the model claims it did: the guest is told how to write a deed in
    his chat — no «в itmo» unless it is his, no pin he does not have; the owner's line is the one it was."""
    live, guest = await guest_of(make_live, tmp_path)
    gpt = live.guest_gpt[UID]
    gpt.on("assistant", says("Записал в план."))
    mark = live.api.mark()
    await say_as(live, UID, "запиши в план")
    (said,) = live.api.texts(chat=UID, since=mark)
    assert said.split("\n\n")[0] == ("Не записал: напиши дело одной строкой, пришлю квитанцию. Снять дату — ответь "
                                     "на квитанцию «без даты», убрать записанное — «Не то» под ней.")

    await guest.kv.set("study_group", True)  # a groupmate: itmo is his, a move there works
    mark = live.api.mark()
    await say_as(live, UID, "запиши в план")
    assert live.api.texts(chat=UID, since=mark) == [
        "Не записал: напиши дело одной строкой, пришлю квитанцию. Перенести пункт — ответь на квитанцию «в itmo» или "
        "«без даты», убрать записанное — «Не то» под ней."]

    live.gpt.on("assistant", says("Записал в план."))
    mark = live.api.mark()
    await live.say("запиши в план")
    assert live.api.texts(since=mark) == [OWNER_NOT_DONE]


# The owner's words a guest's chat model must never read: his studies, quotes, football, portfolio and gym, the
# forum's topics and the pin; itmo only as a joined groupmate's study topic, never the owner's my.itmo site
# «футбол» is his own switch: his chat may offer «включи футбол»
OWNER_WORDS = re.compile(r"студент|котировк|портфел|(?<![а-яё])зал(?:а|у|ом|е|ы)?(?![а-яё])|топик|закреп|"
                         r"my\.itmo|владельц", re.I)
# What he still needs to be told: reminders here, refs, no claims, his notes, the actions; with capture on, how news
# is recorded and the receipt's «Не то»; with it off, that a deed is written here
KEPT = ("«напомни … в …» здесь", "refs", "«не умею»", "его заметки — это идеи и мысли",
        "Действия (поля action и action_arg", "снять дату — действие move")
KEPT_CAPTURE = ("Запись в план", "кнопка «Не то» под квитанцией")
KEPT_PLAIN = ("скажи, что записать его можно, написав дело одной строкой", "добавить дело он пишет сюда")


async def test_guest_prompt_has_no_owner_words(make_live, tmp_path):
    """The chat model of a guest who works is told of his plan, his notes and his chat — not of a
    student's planner, the owner's quotes, football, gym, profile, pin or forum topics."""
    live, guest = await guest_of(make_live, tmp_path)
    gpt = live.guest_gpt[UID]
    gpt.llm.rules = {"идея": {"type": "note"}}
    gpt.on("assistant", news("отчёт до 20.10"))
    await say_as(live, UID, "отчёт до 20.10")
    gpt.on("assistant", news("идея: курс по питону"))
    await say_as(live, UID, "идея: курс по питону")

    gpt.on("assistant", says("Отчёт до вторника."))
    for capture_on in (True, False):  # his chat records news (asks_capture, the default) or only answers
        await guest.kv.set("asks_capture", capture_on)
        await say_as(live, UID, "развей идею и скажи, что у меня на неделе")
        req = last_request(gpt)
        seen = f"{req.system}\n{req.content}"
        assert OWNER_WORDS.findall(seen) == [] and topics_named(seen) <= {"summary"}, (capture_on, seen)
        assert "Ты — ассистент внутри Telegram-бота-планера одного человека." in req.system
        assert [k for k in (*KEPT, *(KEPT_CAPTURE if capture_on else KEPT_PLAIN)) if k not in req.system] == []
        assert "перенести дело в другую тему" not in req.system  # summary is his only topic
        assert "идея: курс по питону" in req.content and "отчёт" in req.content

    # a groupmate who joined: itmo is his study topic, said as such; still no my.itmo, no other topic of the owner's
    await guest.kv.set("study_group", True)
    await guest.kv.set("asks_capture", True)
    await say_as(live, UID, "что у меня на неделе")
    req = last_request(gpt)
    seen = f"{req.system}\n{req.content}"
    assert OWNER_WORDS.findall(seen) == [] and topics_named(seen) == {"summary", "itmo"}
    assert "itmo — учёба группы" in req.system


def labels(method) -> list[str]:
    kb = getattr(method, "reply_markup", None)
    return [b.text for row in kb.inline_keyboard for b in row] if kb is not None else []


async def test_guest_move_names_only_his_roles(make_live, tmp_path):
    """«перенеси отчёт в itmo» from a guest without study: no itmo in any text or button, by the chat model or by a
    reply to the receipt (and no model for that reply); «без даты» still works. A joined groupmate moves to itmo, and
    an item of an old topic of his is offered to move into it as one «уже есть в плане»."""
    live, guest = await guest_of(make_live, tmp_path)
    gpt = live.guest_gpt[UID]
    gpt.llm.rules = {"отчёт": {"title": "отчёт", "type": "deadline", "date": "2026-10-20"}}
    gpt.on("assistant", news("отчёт до 20.10"))
    await say_as(live, UID, "отчёт до 20.10")
    receipt_id = live.api.msg_id(live.last_send())
    (item,) = await guest.items.open_items()
    no_topic = "Тем у тебя нет: все дела в одном плане. Снять дату — ответь «без даты»."

    gpt.on("assistant", says("Предлагаю перенести в itmo.", action="move", action_arg="itmo: отчёт"))
    mark = live.api.mark()
    await say_as(live, UID, "перенеси отчёт в itmo")
    (sent,) = live.api.sends(chat=UID, since=mark)
    assert (sent.text.split("\n\n")[0], labels(sent)) == (no_topic, [])  # (his first answer: and a hint)

    for reply in ("в itmo", "это работа"):  # a topic he does not have, as a reply: said by code, nothing moves
        asked, mark = len(gpt.asked()), live.api.mark()
        await say_as(live, UID, reply, reply_to=receipt_id)
        assert live.api.texts(chat=UID, since=mark) == [no_topic] and len(gpt.asked()) == asked
    assert (await guest.items.get(item.id)).topic == "summary"

    gpt.on("assistant", says("Предлагаю.", action="move", action_arg="itmo без даты: отчёт"))
    mark = live.api.mark()
    await say_as(live, UID, "перенеси отчёт в itmo без даты")
    (sent,) = live.api.sends(chat=UID, since=mark)
    assert sent.text == "<b>Перенести?</b> отчёт · до вт 20.10 → без даты" and labels(sent) == ["✅ Да", "✖ Нет"]

    gpt.on("assistant", says("Предлагаю.", action="move", action_arg="без даты: курсовая"))
    mark = live.api.mark()
    await say_as(live, UID, "курсовую без даты")
    assert live.api.texts(chat=UID, since=mark) == [
        "Не нашёл в плане «курсовая». Напиши, как дело названо в плане, или ответь на его квитанцию «без даты»."]

    mark = live.api.mark()
    await say_as(live, UID, "без даты", reply_to=receipt_id)
    assert (await guest.items.get(item.id)).start_at is None and "itmo" not in "".join(
        live.api.texts(chat=UID, since=mark) + [e.text or "" for e in live.api.edits(since=mark)])

    # a groupmate: itmo is his; a deed an old version filed in gym is offered to move there, not named by gym
    await guest.kv.set("study_group", True)
    old = await guest.items.insert(Item(type=ItemType.TASK, title="лаба по стате", topic="gym",
                                        status=ItemStatus.ACTIVE, source_chat_id=UID, source_msg_id=1))
    gpt.on("assistant", news("лаба по стате", topic="itmo"))
    mark = live.api.mark()
    await say_as(live, UID, "лаба по стате")
    (receipt,) = live.api.sends(chat=UID, since=mark)
    assert receipt.text.startswith("☑️ уже есть в плане: «лаба по стате» — перенести в itmo?")
    assert labels(receipt) == ["➡️ «лаба по стате» в itmo"]
    gpt.on("assistant", says("Предлагаю.", action="move", action_arg="itmo: лаба по стате"))
    mark = live.api.mark()
    await say_as(live, UID, "перенеси лабу в учёбу")
    (sent,) = live.api.sends(chat=UID, since=mark)
    assert sent.text == "<b>Перенести?</b> лаба по стате → в itmo"  # gym is no topic of his: not named
    assert old.id is not None
    mark = live.api.mark()
    await say_as(live, UID, "в спорт", reply_to=receipt_id)
    assert live.api.texts(chat=UID, since=mark) == [
        "Такой темы у тебя нет: кроме общего плана — только itmo (учёба группы). Снять дату — ответь «без даты»."]

    # the owner's texts are the ones they were
    live.gpt.on("assistant", says("Предлагаю.", action="move", action_arg="itmo: курсовая"))
    mark = live.api.mark()
    await live.say("перенеси курсовую в itmo")
    assert live.api.texts(since=mark) == [
        "Не нашёл в плане «курсовая». Напиши, как дело названо в плане, или ответь на его квитанцию «в itmo» / "
        "«без даты»."]


@pytest.mark.nonprod(plan_source="pin")
async def test_guest_has_no_pin_or_my_itmo_left(make_live, tmp_path):
    """The rest a guest could still meet: «Не то» (or «отмена» in reply) on a receipt whose deed is closed spoke of
    the owner's pin; a hide rule of my.itmo an older version let into his base put «my.itmo» into his prompt."""
    live, guest = await guest_of(make_live, tmp_path)
    gpt = live.guest_gpt[UID]
    gpt.on("assistant", news("купить хлеб"))
    await say_as(live, UID, "купить хлеб")
    receipt_id = live.api.msg_id(live.last_send())
    (item,) = await guest.items.open_items()
    await guest.actions.done(item.id)
    capture_id = await guest.db.fetchval("SELECT id FROM captures ORDER BY id DESC LIMIT 1")

    mark = live.api.mark()
    await live.press(f"cap:{capture_id}:undo", under=receipt_id, chat=private(UID), thread=None, user=UID)
    await say_as(live, UID, "отмена", reply_to=receipt_id)
    said = [*live.api.answers(since=mark), *live.api.texts(chat=UID, since=mark)]
    assert said == [capture.KEPT_TOAST_PERSON, capture.KEPT_TOAST_PERSON + "."]
    assert all("закреп" not in (s or "") for s in said)

    await guest.kv.set("myitmo_hide", ["Python (лаб) чт"])
    gpt.on("assistant", says("Пусто."))
    await say_as(live, UID, "что у меня завтра?")
    assert "my.itmo" not in last_request(gpt).system

    # an action his prompt never offers (the owner's my.itmo hide, the owner's settings): no «Да», no /myitmo
    for action, arg in (("hide_lessons", "чт python лаба"), ("setting", "ask_mood true")):  # football is his now
        gpt.on("assistant", says("Предлагаю.", action=action, action_arg=arg))
        mark = live.api.mark()
        await say_as(live, UID, "убери лабу по питону")
        (sent,) = live.api.sends(chat=UID, since=mark)
        assert (sent.text, labels(sent)) == (chat_actions.NOT_OFFERED, []), action

    # the owner's toast and hidden classes are as they were
    live.gpt.on("assistant", news("купить молоко"))
    await live.say("купить молоко")
    mine = live.api.msg_id(live.last_send())
    (milk,) = [i for i in await live.ctx.items.open_items() if i.title == "купить молоко"]
    await live.ctx.actions.done(milk.id)
    row = await live.ctx.db.fetchval("SELECT id FROM captures ORDER BY id DESC LIMIT 1")
    mark = live.api.mark()
    await live.press(f"cap:{row}:undo", under=mine)
    assert live.api.answers(since=mark) == [capture.KEPT_TOAST]
    await live.ctx.kv.set("myitmo_hide", ["Python (лаб) чт"])
    live.gpt.on("assistant", says("Пусто."))
    await live.say("что у меня завтра?")
    assert "Уже скрытые пары my.itmo" in last_request(live.gpt).system


async def test_guest_drop_and_move_to_a_day(make_live, tmp_path):
    """«удали клк» (drop) and «перенеси на пт» (move to a day) are a guest's too: his actions name them, with
    his roles only, and the model's proposal gets «Да» with no topic in its text."""
    live, guest = await guest_of(make_live, tmp_path)
    gpt = live.guest_gpt[UID]
    gpt.llm.rules = {"отчёт": {"title": "отчёт", "type": "deadline", "date": "2026-10-20"}}
    gpt.on("assistant", news("отчёт до 20.10"))
    await say_as(live, UID, "отчёт до 20.10")
    actions = choices(last_request(gpt).system)
    assert "- drop —" in actions and "«на день: слова из названия пункта»" in actions
    assert topics_named(actions) == {"summary"}  # the capture's «всегда summary»: no topic to move to

    gpt.on("assistant", says("Предлагаю перенести.", action="move", action_arg="на пт: отчёт"))
    mark = live.api.mark()
    await say_as(live, UID, "перенеси отчёт на пятницу")
    (sent,) = live.api.sends(chat=UID, since=mark)
    assert sent.text.split("\n\n")[0].startswith("<b>Перенести?</b> отчёт · до вт 20.10 → ")
    assert labels(sent) == ["✅ Да", "✖ Нет"] and topics_named(sent.text) == set()

    gpt.on("assistant", says("Предлагаю удалить.", action="drop", action_arg="отчёт"))
    mark = live.api.mark()
    await say_as(live, UID, "удали отчёт")
    (sent,) = live.api.sends(chat=UID, since=mark)
    assert "отчёт" in sent.text and labels(sent) == ["✅ Да", "✖ Нет"] and topics_named(sent.text) == set()


async def test_guest_training_without_a_time_stays_without_one(make_live, tmp_path):
    """«тренировка в сб» is not «сб 19:00–20:30» for him: the owner's usual hour (training_time, 19:00 by default) is
    not his; one he set himself is."""
    live, guest = await guest_of(make_live, tmp_path)
    gpt = live.guest_gpt[UID]
    saturday = {"type": "event", "title": "тренировка", "date": "2026-10-17"}
    gpt.llm.rules = {"в сб": saturday, "в вс": {**saturday, "date": "2026-10-18"}}
    gpt.on("assistant", news("тренировка в сб", topic="summary"), news("тренировка в вс", topic="summary"))
    await say_as(live, UID, "тренировка в сб", msg_id=700)
    (item,) = await guest.items.by_source(UID, 700)
    assert item.all_day and item.end_at is None and item.start_at.date().isoformat() == "2026-10-17"

    # his own usual hour, set by him: a training without a time is then at it, for 1.5 h
    await guest.kv.set("training_time", "18:30")
    await say_as(live, UID, "тренировка в вс", msg_id=701)
    (item,) = await guest.items.by_source(UID, 701)
    assert not item.all_day and f"{live.ctx.clock.local(item.start_at):%H:%M}" == "18:30"
    assert item.end_at - item.start_at == timedelta(minutes=90)

    # the owner's training without a time is at his usual hour, as before
    live.gpt.llm.rules = {"тренировка": saturday}
    live.gpt.on("assistant", news("тренировка в сб", topic="summary"))
    await live.say("тренировка в сб", msg_id=702)
    (his,) = await live.ctx.items.by_source(live.ctx.chat_id, 702)
    assert not his.all_day and f"{live.ctx.clock.local(his.start_at):%H:%M}" == "19:00"
    assert his.end_at - his.start_at == timedelta(minutes=90)
