"""A joined groupmate's subjects: the group's names, its abbreviations (the owner's
glossary rows that read out to a class of the layer, nothing else of his) and its teachers, through the study layer;
an unclear subject is asked with buttons in his own chat, the sender remembered in his own base."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from planner.features.study.snapshot import STUDY_LAYER, refresh
from planner.features.study import StudyFeature
from planner.models import IncomingMessage, ItemStatus
from planner.services import capture, subjects
from planner.services.chat import chat_text
from tests.fakes import FakeMessenger, StudyHost, make_env, make_msg
from tests.test_capture import news
from tests.test_study import lesson
from tests.test_tenants import UID, MARK, tenant_of

MSK = ZoneInfo("Europe/Moscow")
FRI = date(2026, 10, 16)
STAT = "Математическая статистика"
GEO = "Вычислительная геометрия"
LANG = "Иностранный язык"


async def pair(db, clock, tmp_path, *, joined=True):
    e = await make_env(db, clock, data_dir=str(tmp_path), features=[StudyHost(), StudyFeature()])
    o = e.ctx
    await lesson(o, f"{STAT} (практика)", teacher="Иванов Пётр Степанович")
    await lesson(o, f"{GEO} (лекция)", start=time(12), end=time(13, 30), teacher="Щукин Фёдор Павлович")
    await lesson(o, f"{LANG} (практика)", start=time(15, 20), end=time(16, 50))
    await o.glossary.upsert_many({"стата": STAT, "вычгем": GEO, "мс": MARK}, "user")
    await o.kv.set(subjects.STATE, {STAT: ["anova"], GEO: ["триангуляция"], "Тайный предмет": [MARK.lower()]})
    await refresh(o)
    tg = FakeMessenger(chat_id=UID)
    t = await tenant_of(o, tmp_path, tg=tg, features=[StudyFeature()])
    await t.kv.set("study_group", joined)
    return e, t, tg


def dm(text, msg_id=1, forward_from=None):
    return IncomingMessage(chat_id=UID, msg_id=msg_id, thread_id=None, text=text, topic="private",
                           date=datetime(2026, 10, 14, 11, 0, tzinfo=MSK), forward_from=forward_from,
                           kind="forward" if forward_from else "text")


async def say(t, text, msg_id=1, forward_from=None, *, day=FRI):
    t.llm.responses["assistant"] = news(lines=text)
    t.llm.rules[text] = {"type": "deadline", "date": day.isoformat()}
    await chat_text(t, dm(text, msg_id, forward_from))


async def mine(t, text):
    return [i for i in await t.items.query(statuses=[ItemStatus.ACTIVE]) if i.title == text]


def buttons(sent):
    return [b.text for row in sent.kb.inline_keyboard for b in row]


def data_of(sent, label):
    return next(b.callback_data for row in sent.kb.inline_keyboard for b in row if b.text == label)


async def press(t, sent, label):
    _, cid, action = data_of(sent, label).split(":")
    assert await capture.blocked(t, int(cid), action, msg_id=sent.msg_id) is None
    return await capture.press(t, int(cid), action, chat_id=sent.chat_id, msg_id=sent.msg_id, html=sent.text)


async def test_the_group_s_abbreviation_names_his_subject(db, clock, tmp_path):
    e, t, tg = await pair(db, clock, tmp_path)
    try:
        await say(t, "дз по стате")
        (item,) = await mine(t, "дз по стате")
        assert (item.topic, item.subject) == ("itmo", STAT)
        receipt = tg.sent[-1]
        assert receipt.chat_id == UID and "стата" in receipt.text and "Какой предмет?" not in receipt.text
        (parse,) = [c for task, _, c in t.llm.calls if task == "parse"]
        assert "стата" in parse and STAT in parse and "anova" in parse  # the model reads the group's subjects too
    finally:
        await t.db.close()


async def test_nothing_else_of_the_owner_s_reaches_him(db, clock, tmp_path):
    e, t, tg = await pair(db, clock, tmp_path)
    try:
        layer = e.ctx.extras[STUDY_LAYER]
        slang = layer.slang()  # his rows that read out to a class of the group; not «мс», a word of his own
        assert {"стата": STAT, "вычгем": GEO}.items() <= slang.items() and set(slang.values()) == {STAT, GEO}
        assert set(layer.words()) == {STAT, GEO}  # the words of a subject without a class in the layer stay his
        assert await subjects.names(t) == [GEO, LANG, STAT]
        await say(t, "дз по стате")
        sent = " ".join(f"{r.system}\n{r.content}" for r in t.llm.requests) + " ".join(s.text for s in tg.sent)
        assert MARK not in sent and MARK.lower() not in sent
        assert await subjects.glossary(e.ctx) == await e.ctx.glossary.all()  # the owner's, as it was
    finally:
        await t.db.close()


async def test_a_forward_from_the_group_s_teacher_is_his_subject(db, clock, tmp_path):
    e, t, tg = await pair(db, clock, tmp_path)
    try:
        await say(t, "задачи к летучке", forward_from="Fyodor Shchukin")
        (item,) = await mine(t, "задачи к летучке")
        assert item.subject == GEO
    finally:
        await t.db.close()


async def test_an_unclear_subject_is_asked_with_buttons_and_the_sender_remembered(db, clock, tmp_path):
    e, t, tg = await pair(db, clock, tmp_path)
    try:
        await say(t, "летучка", forward_from="Ассистент Курса")
        (item,) = await mine(t, "летучка")
        receipt = tg.sent[-1]
        assert item.subject is None and "\nКакой предмет?" in receipt.text
        # all his subjects, no guesses by the day, no «другое»
        assert buttons(receipt) == ["вычгем", LANG, "стата", "без предмета", "✖ Не то"]
        assert await press(t, receipt, "вычгем") == "Записал"
        assert (await t.items.get(item.id)).subject == GEO
        assert "вычгем" in receipt.text and "Какой предмет?" not in receipt.text and buttons(receipt) == ["✖ Не то"]
        assert await t.kv.get(subjects.SENDERS) == {"ассистент курса": GEO}
        assert not await e.ctx.kv.get(subjects.SENDERS)  # his answer is his, in his base
        await say(t, "летучка 2", 2, forward_from="Ассистент Курса")
        (second,) = await mine(t, "летучка 2")
        assert second.subject == GEO and "Какой предмет?" not in tg.sent[-1].text
    finally:
        await t.db.close()


async def test_no_subject_is_an_answer_too_and_not_to_takes_it_back(db, clock, tmp_path):
    e, t, tg = await pair(db, clock, tmp_path)
    try:
        await say(t, "летучка")
        receipt = tg.sent[-1]
        assert await press(t, receipt, "без предмета") == "Без предмета"
        (item,) = await mine(t, "летучка")
        assert item.subject is None and buttons(receipt) == ["✖ Не то"]
        assert not await t.kv.get(subjects.SENDERS)  # he wrote it himself: no sender to remember
        assert await press(t, receipt, "✖ Не то") == "Убрал"
        assert await mine(t, "летучка") == []
    finally:
        await t.db.close()


async def test_a_subject_he_hides_is_not_his(db, clock, tmp_path):
    e, t, tg = await pair(db, clock, tmp_path)
    try:
        await t.kv.set("study_hide", ["иностранный"])
        assert await subjects.names(t) == [GEO, STAT]
        await say(t, "летучка")
        assert LANG not in buttons(tg.sent[-1])
    finally:
        await t.db.close()


async def test_before_he_joins_he_has_no_subjects_and_no_question(db, clock, tmp_path):
    e, t, tg = await pair(db, clock, tmp_path, joined=False)
    try:
        assert await subjects.names(t) == [] and "стата" not in await subjects.glossary(t)
        await say(t, "дз по стате")
        assert "Какой предмет?" not in tg.sent[-1].text and len(tg.sent[-1].kb.inline_keyboard) == 1
    finally:
        await t.db.close()


async def test_the_owner_s_own_receipt_asks_when_the_code_cannot_tell(db, clock, tmp_path):
    """The owner is asked too, at once, with all his subjects; a receipt
    whose subject the code knows is as it was — not a line longer."""
    e, t, tg = await pair(db, clock, tmp_path)
    try:
        o = e.ctx
        o.llm.responses["assistant"] = news(lines="летучка")
        o.llm.rules["летучка"] = {"type": "deadline", "date": FRI.isoformat()}
        await chat_text(o, make_msg("летучка", 900, thread_id=90, topic="bot"))
        receipt = o.tg.sent[-1]
        assert receipt.text.splitlines()[-1] == "Какой предмет?"
        assert "без предмета" in buttons(receipt) and "другое" not in buttons(receipt)
        assert buttons(receipt)[:-2] == list((await subjects.shorts(o)).values())
        o.llm.responses["assistant"] = news(lines="дз по стате")
        o.llm.rules["дз по стате"] = {"type": "deadline", "date": FRI.isoformat()}
        await chat_text(o, make_msg("дз по стате", 901, thread_id=90, topic="bot"))
        known = o.tg.sent[-1]
        assert "Какой предмет?" not in known.text and len(known.text.splitlines()) == 1
        assert buttons(known) == ["✖ Не то"]
    finally:
        await t.db.close()


async def test_a_button_names_its_subject_even_after_his_list_changed(db, clock, tmp_path):
    """A button must not hold the subject's place in his list: hiding a subject before the press would shift it."""
    e, t, tg = await pair(db, clock, tmp_path)
    try:
        await say(t, "летучка")
        receipt = tg.sent[-1]
        data = data_of(receipt, LANG)
        await t.kv.set("study_hide", ["вычислительная"])  # the list before LANG gets shorter
        _, cid, action = data.split(":")
        await capture.press(t, int(cid), action, chat_id=UID, msg_id=receipt.msg_id, html=receipt.text)
        (item,) = await mine(t, "летучка")
        assert item.subject == LANG
    finally:
        await t.db.close()


async def test_a_source_s_other_name_of_his_moves_no_guest_line_into_itmo(db, clock, tmp_path):
    """The owner's «сайт» (source = 'source') is the group's slang for the subject, but a groupmate's
    «обновить сайт» in summary stays there."""
    from planner.features.study.snapshot import refresh

    e, t, tg = await pair(db, clock, tmp_path)
    try:
        await e.ctx.glossary.upsert_source({"сайт": STAT})
        await refresh(e.ctx)
        assert (await subjects.glossary(t))["сайт"] == STAT and "сайт" not in await subjects.glossary(t, moving=True)
        t.llm.responses["assistant"] = news(topic="summary", lines="обновить сайт")
        t.llm.rules["обновить сайт"] = {"type": "event", "date": FRI.isoformat()}
        await chat_text(t, dm("обновить сайт", 5))
        (item,) = await mine(t, "обновить сайт")
        assert item.topic == "summary"
    finally:
        await t.db.close()
