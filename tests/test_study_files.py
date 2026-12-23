"""Study from files: a photo or PDF in «бот» fills what the «Учёба»
screen holds — class links first — as one message with one «Да / Нет»; nothing changes before «Да»."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from aiogram.types import Chat, Document, Message, PhotoSize

from planner.features.media import MediaFeature, vision
from planner.features.media.files import FileRef, file_of
from planner.models import Item, ItemStatus, ItemType
from planner.services import chat_actions
from tests.fakes import CHAT, make_env, make_msg

MSK = ZoneInfo("Europe/Moscow")
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32
LECTURE = "Общее языкознание (лекция)"  # synthetic classes, not his
PRACTICE = "Статистика (практика)"
ZOOM = "https://us02web.zoom.us/j/111222333?pwd=fakeFAKE"  # made up
KTALK = "https://itmo.ktalk.ru/fake_room"


def _study(links=(), **rest):
    return {"links": [{"class": c, "url": u} for c, u in links], **rest}


async def _env(db, clock):
    box = await make_env(db, clock, features=[MediaFeature()])
    box.tg.files["ph"] = JPEG_BYTES
    for n, title in enumerate((LECTURE, PRACTICE)):
        await box.ctx.items.insert(Item(
            type=ItemType.EVENT, title=title, status=ItemStatus.ACTIVE, topic="itmo",
            start_at=datetime(2026, 10, 19 + n, 9, 50, tzinfo=MSK),
            meta={"source": f"myitmo:{n}:2026-10-{19 + n}", "schedule_key": "myitmo"}))
    return box


async def _photo(box, study, *, items=(), caption="", msg_id=501):
    box.llm.responses["media_file"] = lambda content: {
        "doc_type": "скриншот чата", "summary": "Ссылки на пары", "items": list(items), "closes_item_id": None,
        "study": study}
    msg = make_msg(caption, msg_id=msg_id, kind="photo", topic="summary")
    await vision.handle_files(box.ctx, msg, [FileRef("ph", "photo", 50_000, "image/jpeg")], chat_role="bot")


def offers(box):
    return [s for s in box.tg.sent if s.kb and any((b.callback_data or "").startswith("ia:")
                                                    for row in s.kb.inline_keyboard for b in row)]


def offer(box):
    found = offers(box)
    assert len(found) == 1, [s.text for s in box.tg.sent]
    (row,) = found[0].kb.inline_keyboard
    assert [b.text for b in row] == ["✅ Да", "✖ Нет"]
    return found[0], int(row[0].callback_data.split(":")[1])


async def test_two_links_on_a_screenshot_are_one_offer_and_yes_sets_both(db, clock):
    box = await _env(db, clock)
    await _photo(box, _study([(LECTURE, ZOOM), (PRACTICE, KTALK)]))
    sent, action = offer(box)
    assert LECTURE in sent.text and PRACTICE in sent.text and "Zoom" in sent.text
    assert await box.ctx.kv.get("class_links") in (None, {})  # nothing before «Да»
    answer = await chat_actions.resolve(box.ctx, action, True)
    assert LECTURE in answer and PRACTICE in answer
    assert await box.ctx.kv.get("class_links") == {LECTURE: ZOOM, PRACTICE: KTALK}
    assert "уже решено" in await chat_actions.resolve(box.ctx, action, True)


async def test_no_changes_nothing(db, clock):
    box = await _env(db, clock)
    await _photo(box, _study([(LECTURE, ZOOM)]))
    _, action = offer(box)
    await chat_actions.resolve(box.ctx, action, False)
    assert await box.ctx.kv.get("class_links") in (None, {})


async def test_the_model_may_name_the_class_its_own_way(db, clock):
    """«лекция общее языкознание» names one class of his: the rule of «запомни» with a link finds it."""
    box = await _env(db, clock)
    await _photo(box, _study([("лекция общее языкознание", ZOOM)]))
    _, action = offer(box)
    await chat_actions.resolve(box.ctx, action, True)
    assert await box.ctx.kv.get("class_links") == {LECTURE: ZOOM}


async def test_an_unknown_class_or_a_bad_url_is_not_offered(db, clock):
    box = await _env(db, clock)
    await _photo(box, _study([("Философия (лекция)", ZOOM), (LECTURE, "javascript:alert(1)")]))
    assert not offers(box)
    assert any("Философия" in s.text and "не нашёл" in s.text for s in box.tg.sent)


async def test_a_file_with_no_study_block_is_as_before(db, clock):
    """An old answer (no study) or an empty one: no offer, the usual «Дел не нашёл»."""
    box = await _env(db, clock)
    await _photo(box, None)
    assert not offers(box)
    assert any("Дел не нашёл" in s.text for s in box.tg.sent)


async def test_the_link_already_set_is_not_offered_again(db, clock):
    box = await _env(db, clock)
    await box.ctx.kv.set("class_links", {LECTURE: ZOOM})
    await _photo(box, _study([(LECTURE, ZOOM)]))
    assert not offers(box)


async def test_the_prompt_lists_his_classes_for_the_links(db, clock):
    box = await _env(db, clock)
    msg = make_msg("", msg_id=1, kind="photo")
    text = await vision.build_prompt_text(box.ctx, msg, [FileRef("ph", "photo")], [])
    assert LECTURE in text and PRACTICE in text


# --- weekly classes from a timetable ---------------------------------------------------------------------------


def _slot(title, day, start, end):
    return {"title": title, "day": day, "start": start, "end": end}


async def _sched_env(db, clock):
    from planner.features.schedule import ScheduleFeature

    box = await make_env(db, clock, features=[MediaFeature(), ScheduleFeature()])
    box.tg.files["ph"] = JPEG_BYTES
    await box.ctx.items.insert(Item(
        type=ItemType.EVENT, title=LECTURE, status=ItemStatus.ACTIVE, topic="itmo",
        start_at=datetime(2026, 10, 19, 9, 50, tzinfo=MSK),  # a Monday
        meta={"source": "myitmo:0:2026-10-19", "schedule_key": "myitmo"}))
    return box


async def _weekly(box, title):
    return [i for i in await box.ctx.items.query(statuses=[ItemStatus.ACTIVE])
            if i.title == title and i.meta.get("rrule")]


async def test_a_timetable_offers_the_classes_my_itmo_does_not_give(db, clock):
    box = await _sched_env(db, clock)
    before = list(await box.ctx.kv.get("classes") or [])
    await _photo(box, _study(classes=[
        _slot("Общее языкознание (лекция)", "mon", "09:50", "11:20"),  # my.itmo has it: silently skipped
        _slot("Китайский язык", "sat", "10:00", "11:30"),
        _slot("Йога (факультатив)", "thu", "18:00", "19:30"),
    ]))
    sent, action = offer(box)
    assert "Китайский язык" in sent.text and "Йога" in sent.text and "Общее" not in sent.text
    assert await box.ctx.kv.get("classes") == before  # nothing before «Да»
    assert "✅" in await chat_actions.resolve(box.ctx, action, True)
    titles = [c["title"] for c in await box.ctx.kv.get("classes")]
    assert titles == [*(c["title"] for c in before), "Китайский язык", "Йога (факультатив)"]
    (chinese,) = await _weekly(box, "Китайский язык")
    assert chinese.meta["rrule"] == "FREQ=WEEKLY;BYDAY=SA" and chinese.start_at.hour == 10


async def test_a_broken_or_known_class_is_not_offered(db, clock):
    box = await _sched_env(db, clock)
    known = (await box.ctx.kv.get("classes") or [None])[0]
    slots = [_slot("Плохое время", "sat", "25:00", "26:00"), _slot("Наоборот", "sat", "12:00", "10:00"),
             _slot("Без дня", "суббота", "10:00", "11:00")]
    if known:
        slots.append(_slot(known["title"], known["day"], known["start"], known["end"]))
    await _photo(box, _study(classes=slots))
    assert not offers(box)


async def test_without_the_timetable_feature_classes_are_not_offered(db, clock):
    box = await _env(db, clock)  # media only
    await _photo(box, _study(classes=[_slot("Китайский язык", "sat", "10:00", "11:30")]))
    assert not offers(box)


async def test_links_and_classes_are_one_offer(db, clock):
    box = await _sched_env(db, clock)
    await _photo(box, _study([(LECTURE, ZOOM)], classes=[_slot("Китайский язык", "sat", "10:00", "11:30")]))
    sent, action = offer(box)
    assert "1)" in sent.text and "2)" in sent.text
    await chat_actions.resolve(box.ctx, action, True)
    assert await box.ctx.kv.get("class_links") == {LECTURE: ZOOM}
    assert await _weekly(box, "Китайский язык")


# --- hidden classes and the lab day -------------------------------------------------------------------------------

PYTHON_LAB = "Разработка на Python (лаба)"


async def _hide_env(db, clock):
    box = await _env(db, clock)
    await box.ctx.items.insert(Item(
        type=ItemType.EVENT, title=PYTHON_LAB, status=ItemStatus.ACTIVE, topic="itmo",
        start_at=datetime(2026, 10, 22, 10, 0, tzinfo=MSK),  # a Thursday
        meta={"source": "myitmo:9:2026-10-22", "schedule_key": "myitmo"}))
    return box


async def test_a_class_he_marks_as_not_his_is_offered_hidden(db, clock):
    box = await _hide_env(db, clock)
    await _photo(box, _study(hide=["четверг питон лаба"], lab_day=None), caption="скрой лабы по python в чт")
    sent, action = offer(box)
    assert "не показывать пары «чт python лаба»" in sent.text
    assert await box.ctx.kv.get("myitmo_hide") in (None, [])
    await chat_actions.resolve(box.ctx, action, True)
    assert await box.ctx.kv.get("myitmo_hide") == ["чт python лаба"]


async def test_a_hide_rule_that_catches_no_class_or_is_set_is_not_offered(db, clock):
    box = await _hide_env(db, clock)
    await box.ctx.kv.set("myitmo_hide", ["чт python лаба"])
    await _photo(box, _study(hide=["философия", "чт python лаба", "чт"], lab_day=None))
    assert not offers(box)


async def test_the_lab_day_is_offered_in_his_words(db, clock):
    box = await _hide_env(db, clock)
    await _photo(box, _study(hide=[], lab_day="thu"))
    sent, action = offer(box)
    assert "день лаб — чт" in sent.text
    await chat_actions.resolve(box.ctx, action, True)
    assert await box.ctx.kv.get("lab_day") == "thu"
    box.tg.sent.clear()
    await _photo(box, _study(hide=[], lab_day="thu"), msg_id=502)  # the same again: nothing to offer
    assert not offers(box)


async def test_keys_he_may_not_change_are_never_offered(db, clock, monkeypatch):
    """A person without the right to a key (a guest, once files are his) gets no line for it."""
    from planner.services import rights

    box = await _hide_env(db, clock)
    monkeypatch.setattr(rights, "can_edit", lambda ctx, key, chat=False: False)
    await _photo(box, _study([(LECTURE, ZOOM)], hide=["чт python лаба"], lab_day="thu"))
    assert not offers(box)


async def test_a_broken_study_offer_never_costs_the_file_its_answer(db, clock, monkeypatch):
    """The items are already in the plan when the offer is built; its failure is logged, and the
    file still gets its usual answer."""
    from planner.features.media import study_files

    async def broken(ctx, study):
        raise RuntimeError("boom")

    box = await _env(db, clock)
    monkeypatch.setattr(study_files, "offer", broken)
    await _photo(box, _study([(LECTURE, ZOOM)]))
    assert any("Дел не нашёл" in s.text for s in box.tg.sent)


# --- a guest's subjects he does not take, from a file -----------------------------------------------------------


async def _guest(db, clock, tmp_path, *, joined=True):
    """A groupmate of the owner's group (tests/test_study_subjects.pair) who can send a photo."""
    from tests.test_study_subjects import pair

    e, t, tg = await pair(db, clock, tmp_path, joined=joined)
    tg.files["ph"] = JPEG_BYTES
    return e, t, tg


async def _his_photo(t, study, *, msg_id=601):
    t.llm.responses["media_file"] = lambda content: {
        "doc_type": "расписание", "summary": "Пары", "items": [], "closes_item_id": None, "study": study}
    msg = make_msg("", msg_id=msg_id, kind="photo", topic="summary", thread_id=None)
    await vision.handle_files(t, msg, [FileRef("ph", "photo", 50_000, "image/jpeg")], chat_role="private")


def _offers_of(tg):
    return [s for s in tg.sent if s.kb and any((b.callback_data or "").startswith("ia:")
                                                for row in s.kb.inline_keyboard for b in row)]


async def test_a_guest_hides_the_group_s_subject_his_file_says_he_does_not_take(db, clock, tmp_path):
    from tests.test_study_subjects import LANG

    e, t, tg = await _guest(db, clock, tmp_path)
    try:
        await t.kv.set("study_hide", ["физра"])
        await _his_photo(t, _study(hide=["иностранный язык"], classes=[], lab_day=None))
        (sent,) = _offers_of(tg)
        assert "иностранный язык" in sent.text and "study_hide" not in sent.text
        assert await t.kv.get("study_hide") == ["физра"]  # nothing before «Да»
        action = int(sent.kb.inline_keyboard[0][0].callback_data.split(":")[1])
        answer = await chat_actions.resolve(t, action, True)
        assert await t.kv.get("study_hide") == ["физра", LANG.lower()]
        assert "[" not in answer and LANG.lower() in answer  # in his words, not a JSON list
    finally:
        await t.db.close()


async def test_a_guest_gets_no_line_for_the_owner_s_keys_or_a_subject_not_of_the_group(db, clock, tmp_path):
    from tests.test_study_subjects import STAT

    e, t, tg = await _guest(db, clock, tmp_path)
    try:
        await _his_photo(t, _study([(f"{STAT} (практика)", ZOOM)], hide=["философия"], classes=[], lab_day="thu"))
        assert not _offers_of(tg)
        assert await t.kv.get("class_links") in (None, {}) and await t.kv.get("lab_day") in (None, "")
    finally:
        await t.db.close()


async def test_a_guest_who_did_not_join_the_group_gets_nothing_to_hide(db, clock, tmp_path):
    e, t, tg = await _guest(db, clock, tmp_path, joined=False)
    try:
        await _his_photo(t, _study(hide=["иностранный язык"], classes=[], lab_day=None))
        assert not _offers_of(tg)
    finally:
        await t.db.close()


async def test_the_prompt_lists_the_group_s_subjects_for_a_guest(db, clock, tmp_path):
    from tests.test_study_subjects import LANG, STAT

    e, t, tg = await _guest(db, clock, tmp_path)
    try:
        msg = make_msg("", msg_id=1, kind="photo")
        text = await vision.build_prompt_text(t, msg, [FileRef("ph", "photo")], [])
        assert STAT in text and LANG in text
    finally:
        await t.db.close()


# --- a whole week on one screenshot, and «проверь ещё раз» under its answer ------------------------------------

WIDE = "широкий скрин: лучше пришли как файл (без сжатия)"
AGAIN = "проверь ещё раз, пятница не попала"


def test_the_prompt_walks_a_timetable_day_by_day_and_names_the_empty_days():
    prompt = vision.SYSTEM_PROMPT
    assert "расписани" in prompt and "по порядку" in prompt and "«пусто»" in prompt
    assert "пн, вт, ср, чт, пт, сб, вс" in prompt


async def test_a_week_of_17_classes_is_offered_whole(db, clock):
    """A week's screenshot read short (the last days cut off) is read again on request."""
    box = await _sched_env(db, clock)
    before = len(await box.ctx.kv.get("classes") or [])
    days = ("mon", "tue", "wed", "thu", "fri", "sat")
    week = [_slot(f"Предмет {n}", days[n // 3], f"{16 + n % 3 * 2}:05", f"{17 + n % 3 * 2}:35") for n in range(17)]
    await _photo(box, _study(classes=week))
    sent, action = offer(box)
    assert all(f"Предмет {n}" in sent.text for n in range(17))
    await chat_actions.resolve(box.ctx, action, True)
    assert len(await box.ctx.kv.get("classes")) == before + 17


async def test_classes_over_the_limit_are_said_not_dropped_silently(db, clock):
    box = await _sched_env(db, clock)
    week = [_slot(f"Предмет {n}", "mon", f"{8 + n // 4:02d}:{n % 4 * 15:02d}", "23:50") for n in range(40)]
    await _photo(box, _study(classes=week))
    sent, _ = offer(box)
    assert "не поместилось: 10 пар" in sent.text and len(sent.text) < 4000


@pytest.mark.parametrize(("width", "height", "kind", "said"), [
    (1280, 600, "photo", True), (1280, 640, "photo", False), (1280, 831, "photo", False),
    (600, 1280, "photo", False), (1280, 600, "document", False)])
async def test_a_photo_wider_than_two_to_one_is_asked_for_as_a_file(db, clock, width, height, kind, said):
    box = await _env(db, clock)
    box.llm.responses["media_file"] = lambda content: {
        "doc_type": "расписание", "summary": "Пары", "items": [], "closes_item_id": None, "study": None}
    size = PhotoSize(file_id="ph", file_unique_id="u", width=width, height=height, file_size=1_000)
    at, chat = datetime(2026, 10, 16, tzinfo=MSK), Chat(id=CHAT, type="supergroup")
    doc = Document(file_id="ph", file_unique_id="u", file_name="week.png", mime_type="image/png")
    ref = file_of(Message(message_id=501, date=at, chat=chat, photo=[size]) if kind == "photo" else
                  Message(message_id=501, date=at, chat=chat, document=doc))
    assert ref is not None
    await vision.handle_files(box.ctx, make_msg("", msg_id=501, kind="photo"), [ref], chat_role="bot")
    assert (WIDE in box.tg.sent[-1].text) is said


def _task(title):
    return {"type": "task", "title": title, "date": None, "start_time": None, "end_date": None, "end_time": None,
            "topic_guess": "itmo", "subject": None, "stage": None, "confidence": 0.9, "source": title, "url": None}


def _file_calls(box):
    return [content for task, _, content in box.llm.calls if task == "media_file"]


async def _reply_in_chat(box, text, sent, *, msg_id=502):
    from planner.services.chat import chat_text

    await chat_text(box.ctx, make_msg(text, msg_id=msg_id, topic="bot", reply_to=sent.msg_id), quoted=sent.text)


@pytest.mark.parametrize("answer", ["offer", "receipt", "nothing"])
@pytest.mark.parametrize("said", [AGAIN, "проверь ещё раз", "Не увидел субботу", "еще раз"])
async def test_check_again_under_a_file_s_answer_reads_the_same_file_with_the_hint(db, clock, answer, said):
    box = await _env(db, clock)
    await _photo(box, _study([(LECTURE, ZOOM)]) if answer == "offer" else None,
                 items=[_task("лаба 5")] if answer == "receipt" else [], caption="моё расписание")
    first = box.tg.sent[-1]
    await _reply_in_chat(box, said, first)
    one, two = _file_calls(box)
    assert two[0] == one[0]  # the same picture
    assert said in two[-1]["text"] and "моё расписание" in two[-1]["text"]
    assert not [t for t, _, _ in box.llm.calls if t == "assistant"]  # not a deed, no chat model
    assert box.tg.sent[-1] is not first and box.tg.sent[-1].reply_to == 502
    assert not [s for s in box.tg.sent if "Не записал" in s.text]


async def test_the_second_answer_may_be_checked_again_too_and_a_redelivered_reply_runs_once(db, clock):
    box = await _env(db, clock)
    await _photo(box, None)
    await _reply_in_chat(box, "проверь ещё раз", box.tg.sent[-1])
    second = box.tg.sent[-1]
    await _reply_in_chat(box, "пятницу не увидел", second, msg_id=503)
    await _reply_in_chat(box, "пятницу не увидел", second, msg_id=503)  # aiogram hands it again
    assert len(_file_calls(box)) == 3


async def test_other_replies_under_a_file_s_receipt_stay_as_they_were(db, clock):
    """A date still dates the item; a question, a reminder with «ещё раз» never read the file again."""
    box = await _env(db, clock)
    box.llm.responses["assistant"] = lambda content: {"text": "ок", "action": "none", "action_arg": ""}
    await _photo(box, None, items=[_task("лаба 5")])
    receipt = box.tg.sent[-1]
    await _reply_in_chat(box, "24.11", receipt)
    (item,) = await box.ctx.items.by_source(CHAT, 501)
    assert item.start_at is not None and (item.start_at.day, item.start_at.month) == (24, 11)
    await _reply_in_chat(box, "а это сложно?", receipt, msg_id=503)
    await _reply_in_chat(box, "напомни ещё раз завтра в 10:00", receipt, msg_id=504)
    await _reply_in_chat(box, "проверь завтра почту", receipt, msg_id=505)
    assert len(_file_calls(box)) == 1
    assert len([t for t, _, _ in box.llm.calls if t == "assistant"]) == 2  # both questions went to the chat model


async def test_check_again_elsewhere_is_the_chat_s(db, clock):
    """Under a message that answers no file, or with no reply at all, the words are the chat model's as before."""
    box = await _env(db, clock)
    box.llm.responses["assistant"] = lambda content: {"text": "ок", "action": "none", "action_arg": ""}
    await _photo(box, None)
    await box.ctx.tg.send("просто сообщение")
    await _reply_in_chat(box, "проверь ещё раз", box.tg.sent[-1])
    assert len(_file_calls(box)) == 1 and [t for t, _, _ in box.llm.calls if t == "assistant"]


async def test_an_album_is_read_again_whole_and_what_it_said_before_is_no_twin(db, clock):
    box = await _env(db, clock)
    box.tg.files["ph2"] = JPEG_BYTES + b"2"
    box.llm.responses["media_file"] = lambda content: {
        "doc_type": "скан", "summary": "", "items": [_task("лаба 5")], "closes_item_id": None, "study": None}
    files = [FileRef("ph", "photo", 50_000, "image/jpeg"), FileRef("ph2", "photo", 50_000, "image/jpeg")]
    await vision.handle_files(box.ctx, make_msg("", msg_id=501, kind="photo"), files, chat_role="bot")
    await _reply_in_chat(box, "ещё раз", box.tg.sent[-1])
    one, two = _file_calls(box)
    assert two[:2] == one[:2] and one[0] != one[1]
    assert len([i for i in await box.ctx.items.query(statuses=[ItemStatus.ACTIVE]) if i.title == "лаба 5"]) == 1


async def test_a_guest_has_his_file_read_again_too(db, clock, tmp_path):
    from planner.services.chat import chat_text

    e, t, tg = await _guest(db, clock, tmp_path)
    try:
        await MediaFeature().on_startup(t)  # guest_ready: the production context starts it, this fixture does not
        await _his_photo(t, None)
        answer = tg.sent[-1]
        calls = len(t.llm.calls)
        await chat_text(t, make_msg(AGAIN, msg_id=602, topic="private", thread_id=None, reply_to=answer.msg_id))
        assert [c[0] for c in t.llm.calls[calls:]] == ["media_file"]
    finally:
        await t.db.close()


async def test_a_week_read_as_17_dated_items_is_recorded_whole(db, clock):
    """The model may call the week's classes one-off (items, not classes): none is cut off there either."""
    box = await _env(db, clock)
    await _photo(box, None, items=[_task(f"пара {n}") for n in range(17)])
    assert len(await box.ctx.items.by_source(CHAT, 501)) == 17
