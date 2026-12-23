"""A study task sent to «бот» is written one way — the task (its link), its deadline, soft or hard if said;
the subject lives in its field, never in the title, and the raw «Soft deadline 8 нояб. 2026 г.,» never does."""

import pytest

from planner.features.media import MediaFeature, vision
from planner.features.media.files import FileRef
from planner.models import ItemType
from planner.text.deadlines import deadline_kind, task_title
from tests.fakes import CHAT, make_env, make_msg
from tests.test_capture import env, news, send  # noqa: F401 - env: the «бот» fixture

GO = "Программирование распределённых сервисов"
CARD = "parser, inventory_service Stage 2"  # a synthetic task card
URL = "https://edu.example.org/tasks/parser"
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32


def _raw(title, *, source, date, subject=None, url=None, type_="deadline", topic="itmo"):
    return {"type": type_, "title": title, "date": date, "start_time": None, "end_date": None, "end_time": None,
            "topic_guess": topic, "subject": subject, "stage": None, "confidence": 0.9, "source": source, "url": url}


async def _env(db, clock):
    box = await make_env(db, clock, features=[MediaFeature()])
    await box.ctx.kv.set("state:subjects", {GO: ["урны"]})
    await box.ctx.glossary.upsert_many({"тв": GO}, "user")
    box.tg.files["ph"] = JPEG_BYTES
    return box


async def _photo(box, caption, items, msg_id):
    box.llm.responses["media_file"] = lambda content: {
        "doc_type": "скриншот задания", "summary": "Задание с двумя сроками", "items": items, "closes_item_id": None}
    msg = make_msg(caption, msg_id=msg_id, kind="photo", topic="summary")
    await vision.handle_files(box.ctx, msg, [FileRef("ph", "photo", 50_000, "image/jpeg")], chat_role="bot")
    return sorted(await box.ctx.items.by_source(CHAT, msg_id), key=lambda i: i.start_at)


async def test_a_card_with_two_deadlines_is_two_items_in_his_format(db, clock):
    """The model quoted the caption and the card's lines as they were: the titles are the card's task, the subject
    is his «тв», each deadline says soft or hard, both carry the task's link."""
    box = await _env(db, clock)
    soft, hard = await _photo(box, "новый дд по тв", [
        _raw("новый дд по тв", source="новый дд по тв; Soft deadline 8 нояб. 2026 г.,", date="2026-11-08"),
        _raw(CARD, source="Hard deadline 15 нояб. 2026 г.,", date="2026-11-15", url=URL),
    ], msg_id=301)
    assert (soft.title, soft.start_at.date().isoformat()) == (f"{CARD}, мягкий дд", "2026-11-08")
    assert (hard.title, hard.start_at.date().isoformat()) == (f"{CARD}, хард дд", "2026-11-15")
    for item in (soft, hard):
        assert item.subject == GO and item.topic == "itmo" and item.type == ItemType.DEADLINE
        assert item.meta.get("url") == URL
        assert "deadline" not in item.title.lower() and "тв" not in item.title.split()


async def test_a_caption_that_names_the_task_names_it(db, clock):
    """«лаба 3 по тв» is his name for it: it stays, the card's name does not replace it; one deadline, no mark."""
    box = await _env(db, clock)
    (item,) = await _photo(box, "лаба 3 по тв https://edu.example.org/lab3", [
        _raw(CARD, source="лаба 3 по тв; Deadline 8 нояб. 2026 г.,", date="2026-11-08", subject=GO),
    ], msg_id=302)
    assert item.title == "лаба 3 по тв" and item.subject == GO
    assert item.meta.get("url") == "https://edu.example.org/lab3"


async def test_a_card_with_no_caption_and_no_task_name_still_drops_the_raw_line(db, clock):
    """No caption, and the hard line names no task: the sibling's name is borrowed, never the raw «Hard deadline …»."""
    box = await _env(db, clock)
    first, second = "новый дд по тв; Soft deadline 8 нояб. 2026 г.,", "Hard deadline 15 нояб. 2026 г.,"
    soft, hard = await _photo(box, "", [
        _raw(first, source=first, date="2026-11-08"),
        _raw(second, source=second, date="2026-11-15"),
    ], msg_id=304)
    assert "deadline" not in soft.title.lower() and "deadline" not in hard.title.lower()
    assert hard.title == "новый дд по тв, хард дд"


async def test_a_deed_not_about_study_is_left_as_it_was(db, clock):
    box = await _env(db, clock)
    (item,) = await _photo(box, "", [
        _raw("оплатить интернет", source="оплатить интернет до 8 ноября", date="2026-11-08", topic="summary"),
    ], msg_id=303)
    assert item.title == "оплатить интернет" and item.subject is None and "url" not in item.meta


@pytest.mark.parametrize(("text", "kind"), [
    ("Soft deadline 8 нояб. 2026 г.,", "мягкий"), ("HARD DEADLINE 15.11", "хард"), ("дз по тв, мягкий дд", "мягкий"),
    ("жёсткий дедлайн в пт", "хард"), ("хард дд", "хард"), ("Deadline 8 нояб.", None), ("дз по тв", None),
])
def test_deadline_kind(text, kind):
    assert deadline_kind(text) == kind


@pytest.mark.parametrize(("title", "name"), [
    ("новый дд по тв; Soft deadline 8 нояб. 2026 г.,", "новый дд по тв"),
    ("Hard deadline 15 нояб. 2026 г.,", ""),
    ("дз по тв урны, мягкий дд", "дз по тв урны"),
    ("лаба 3 по тв; Deadline 8 нояб. 2026 г., 23:59 GMT+3", "лаба 3 по тв"),
])
def test_task_title_drops_the_raw_deadline(title, name):
    assert task_title(title) == name


async def test_a_forwarded_card_text_drops_its_raw_deadline_line(env):  # noqa: F811
    """Text news (a forward of the card's text): the title keeps the task, «Soft deadline …» becomes «мягкий дд»."""
    line = "parser Stage 2; Soft deadline 8 нояб. 2026 г., 23:59"
    env.llm.responses["assistant"] = news(topic="itmo", lines=line)
    env.llm.rules = {"parser": {"type": "deadline", "title": line, "date": "2026-11-08"}}
    await send(env, line, msg_id=304)
    (item,) = await env.ctx.items.by_source(CHAT, 304)
    assert item.title == "parser Stage 2, мягкий дд" and item.start_at.date().isoformat() == "2026-11-08"


async def test_a_typed_soft_deadline_stays_as_he_wrote_it(env):  # noqa: F811
    env.llm.responses["assistant"] = news(topic="itmo", lines="дз 4 урны, мягкий дд 08.11")
    env.llm.rules = {"дз 4": {"type": "deadline", "title": "дз 4 урны, мягкий дд", "date": "2026-11-08"}}
    await send(env, "дз 4 урны, мягкий дд 08.11", msg_id=305)
    (item,) = await env.ctx.items.by_source(CHAT, 305)
    assert item.title == "дз 4 урны, мягкий дд"


async def test_two_tasks_on_one_screenshot_keep_their_own_names_and_links(db, clock):
    box = await _env(db, clock)
    items = await _photo(box, "новый дд по тв", [
        _raw(CARD, source="Soft deadline 8 нояб. 2026 г.,", date="2026-11-08", url=URL),
        _raw("новый дд по тв", source="Hard deadline 15 нояб. 2026 г.,", date="2026-11-15"),
        _raw("таблицы, часть 3", source="Deadline 16 нояб. 2026 г.,", date="2026-11-16"),
    ], msg_id=306)
    titles = [i.title for i in items]
    assert titles[0] == f"{CARD}, мягкий дд" and titles[2] == "таблицы, часть 3"
    assert titles[1] == "новый дд по тв, хард дд"  # not given the first task's name, nor the raw line
    assert items[0].meta.get("url") == URL and "url" not in items[2].meta


@pytest.mark.parametrize("title", ["прочитать статью про deadline scheduling", "хардкод конфига в лабе"])
def test_words_that_only_look_like_a_deadline_stay(title):
    assert task_title(title) == title and deadline_kind(title) is None
