"""A student's subjects: the names from my.itmo, the words that tell each one
(one model call per new subject), the subject set by code from the whole message, the closed list in the parse."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from planner.services import subjects
from planner.text.subjects import canonical
from tests.fakes import GLOSSARY, make_env, make_msg

MSK = ZoneInfo("Europe/Moscow")
WORDS = {"Общее языкознание": ["umlaut", "ablaut", "svo", "ipa", "префикс", "суффикс"],
         "История музыки": ["opera", "sonata", "fugue", "кантата"]}
HW2 = ("Домашка 2, срок 8.11.\n\nТема 1 (SVO): примеры к UMLAUT.\n"
       "Тема 2 (IPA): примеры к ABLAUT.")


@pytest.fixture
async def env(db, clock):
    e = await make_env(db, clock)
    return e


async def lesson(env, title):
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title=title, topic="itmo", status=ItemStatus.ACTIVE,
                                    start_at=datetime(2026, 10, 20, 10, 0, tzinfo=MSK),
                                    meta={"source": "myitmo:1:2026-10-20"}))


def test_the_words_of_one_subject_name_it():
    assert subjects.named_in(HW2, list(WORDS), {}, WORDS) == "Общее языкознание"


def test_words_of_two_subjects_name_none():
    assert subjects.named_in("umlaut на opera", list(WORDS), {}, WORDS) is None


def test_a_word_two_subjects_share_tells_nothing():
    shared = {**WORDS, "История музыки": [*WORDS["История музыки"], "ipa"]}
    assert subjects.named_in("дз по ipa", list(shared), {}, shared) is None


def test_dz_alone_names_nothing():
    assert subjects.named_in("дз 2 до 8.11", list(WORDS), {}, WORDS) is None


# The subjects of a base: a short word like «стата» or «теорию» must not be read as another subject's word
BASE = {"Теория вероятностей и временные ряды": ["bayes", "стационарность", "рядов"],
          "Математическая статистика": ["anova", "chi2"],
          "Вычислительная геометрия": ["триангуляция", "теорема"]}


def test_a_word_that_only_starts_the_same_is_another_word():
    glossary = {"стата": "статистика"}
    for text in ("стата - лаба 2", "стату деф", "прочитать теорию для дз Museum"):
        assert subjects.named_in(text, list(BASE), glossary, BASE) is None, text
    assert canonical("стата", list(BASE), BASE) is None  # the model's «стата» is no теорвер


def test_one_word_in_its_forms_still_names_the_subject():
    assert subjects.named_in("лаба по рядам", list(BASE), {}, BASE) == list(BASE)[0]
    assert subjects.named_in("кр по вычислительной геометрии", list(BASE), {}, BASE) == list(BASE)[2]
    assert subjects.named_in("дз по общему языкознанию", list(WORDS), {}, WORDS) == "Общее языкознание"
    assert subjects.named_in("теория вероятностей временными рядами", list(BASE), {},
                             {}) == list(BASE)[0]


async def test_refresh_asks_the_model_once_per_new_subject(env):
    await lesson(env, "Общее языкознание (лекция)")
    await lesson(env, "Общее языкознание (лаба)")
    env.llm.responses["subject_words"] = lambda content: {
        "subjects": [{"name": "Общее языкознание", "words": ["UMLAUT", "ABLAUT", "дз"]}]}
    await subjects.refresh(env.ctx)
    await subjects.refresh(env.ctx)
    assert [t for t, _, _ in env.llm.calls] == ["subject_words"]
    assert await subjects.words(env.ctx) == {"Общее языкознание": ["umlaut", "ablaut"]}  # «дз» is every subject's

    await lesson(env, "История музыки (лаба)")
    env.llm.responses["subject_words"] = lambda content: {
        "subjects": [{"name": "История музыки", "words": ["Opera"]}]}
    await subjects.refresh(env.ctx)
    asked = [c for t, _, c in env.llm.calls if t == "subject_words"]
    assert len(asked) == 2 and "История музыки" in asked[-1] and "Общее" not in asked[-1]
    assert await subjects.words(env.ctx) == {"Общее языкознание": ["umlaut", "ablaut"], "История музыки": ["opera"]}


async def test_refresh_keeps_the_names_when_the_model_fails(env):
    await lesson(env, "Общее языкознание (лекция)")
    await subjects.refresh(env.ctx)  # no scripted answer: the provider raises
    assert await subjects.words(env.ctx) == {"Общее языкознание": []}


async def test_the_parse_gets_the_closed_list_and_a_subject_off_it_is_dropped(env):
    await env.ctx.kv.set(subjects.STATE, WORDS)
    due = {"type": "deadline", "date": "2026-11-24"}
    env.llm.rules = {"дз 3": {**due, "title": "дз 3", "subject": "IPA/SVO"},
                     "лаба": {**due, "title": "лаба", "subject": "общее языкознание"},
                     "эссе": {**due, "title": "эссе", "subject": "философия"}}
    await env.ctx.intake.handle_message(make_msg("дз 3 до 24.11\nлаба до 24.11\nэссе до 24.11", msg_id=801,
                                                 topic="itmo"))
    by_title = {i.title: i for i in await env.ctx.items.by_source(env.ctx.owner.chat_id, 801)}
    assert by_title["дз 3"].subject == by_title["лаба"].subject == "Общее языкознание"  # «IPA/SVO»: its words
    assert by_title["эссе"].subject is None  # not one of his
    assert "Предметы семестра" in env.llm.calls[-1][2] and "Общее языкознание: umlaut" in env.llm.calls[-1][2]


async def test_a_line_about_two_subjects_is_two_items_each_with_its_own(env):
    """«прочитать теорию для дз umlaut + opera» is two deeds of two subjects: the
    parse is told so, and the code keeps each item's own subject from the closed list."""
    await env.ctx.kv.set(subjects.STATE, WORDS)
    due = {"type": "deadline", "date": "2026-11-24"}
    env.llm.rules = {"теорию": [{**due, "title": "прочитать теорию для дз umlaut", "subject": "Общее языкознание"},
                                {**due, "title": "прочитать теорию для дз opera", "subject": "История музыки"}]}
    await env.ctx.intake.handle_message(make_msg("прочитать теорию для дз umlaut + opera до 24.11", msg_id=804,
                                                 topic="itmo"))
    items = await env.ctx.items.by_source(env.ctx.owner.chat_id, 804)
    assert {i.subject for i in items} == {"Общее языкознание", "История музыки"}
    assert "двух предметов — два пункта" in env.llm.calls[-1][2]


async def test_without_his_subjects_the_parse_keeps_the_old_way(env):
    env.llm.rules = {"дз вычгем": {"type": "deadline", "title": "дз вычгем", "date": "2026-11-24", "subject": "вычгем"}}
    await env.ctx.intake.handle_message(make_msg("дз вычгем до 24.11", msg_id=802, topic="itmo"))
    (item,) = await env.ctx.items.by_source(env.ctx.owner.chat_id, 802)
    assert item.subject == "вычгем" and "Предметы семестра" not in env.llm.calls[-1][2]


async def test_news_in_bot_gets_the_subject_its_whole_text_names(env):
    """The model's line may lose the subject's words; the subject comes from the whole message."""
    from planner.services import capture

    await env.ctx.kv.set(subjects.STATE, WORDS)
    env.llm.rules = {"дз 2": {"type": "deadline", "title": "дз 2", "date": "2026-11-08"}}
    src = make_msg(HW2, msg_id=803, topic="bot")
    rec = await capture.record(env.ctx, src, "itmo", "дз 2 до 8.11")
    (item,) = rec.created
    assert (await env.ctx.items.get(item.id)).subject == "Общее языкознание"


def test_a_phrase_or_a_common_word_from_the_model_is_no_word():
    """«learning rate» must not split into «learning» and «rate», which tell no subject."""
    from planner.text.subjects import clean

    assert clean(["UMLAUT", "learning rate", "data", "префикс", "IPA/SVO", "дз"]) == ["umlaut", "префикс", "ipa",
                                                                                     "svo"]


async def test_words_asked_by_an_older_prompt_are_asked_again_once(env):
    await lesson(env, "Общее языкознание (лекция)")
    await env.ctx.kv.set(subjects.STATE, {"Общее языкознание": ["backpropagation"]})  # no version: the first prompt
    env.llm.responses["subject_words"] = lambda content: {
        "subjects": [{"name": "Общее языкознание", "words": ["UMLAUT", "ABLAUT", "SVO", "IPA"]}]}
    await subjects.refresh(env.ctx)
    await subjects.refresh(env.ctx)
    assert [t for t, _, _ in env.llm.calls] == ["subject_words"]
    assert await subjects.words(env.ctx) == {"Общее языкознание": ["umlaut", "ablaut", "svo", "ipa"]}
    assert subjects.named_in(HW2, ["Общее языкознание"], {}, await subjects.words(env.ctx)) == "Общее языкознание"


MYITMO = ["Общее языкознание", "Системное программирование", "Вычислительная геометрия",
          "Теория вероятностей и временные ряды", "Математическая статистика",
          "История музыки", "Музейное дело"]


@pytest.mark.parametrize(("text", "subject"), [
    ("дз 2 по яз", "Общее языкознание"),
    ("лаба по системке", "Системное программирование"),
    ("пр по рядам", "Теория вероятностей и временные ряды"),
    ("дз по теорверу", "Теория вероятностей и временные ряды"),
    ("стату деф", "Математическая статистика"),
    ("клк по вч гему", "Вычислительная геометрия"),
    ("сдать дз вычгем", "Вычислительная геометрия"),
    ("прочитать теорию для дз Museum", "Музейное дело"),
    ("музей дз 1", "Музейное дело"),
    ("клк", None),
    ("дз 2 до пт", None),
    ("встреча рядом с домом", None),
])
def test_abbreviations_in_any_form_name_the_subject(text, subject):
    """Study items in short words, read by the glossary of the base."""
    assert subjects.named_in(text, MYITMO, GLOSSARY, {}) == subject


# --- the teacher of my.itmo, a remembered sender, the day of a class only as a candidate ----------------------

GEO, STAT, ROWS = MYITMO[2], MYITMO[4], MYITMO[3]
ENG = "English / Английский язык"
TEACHERS = {"Щукин Фёдор Павлович": [GEO], "Белова Вера Николаевна": [ROWS],
            "Громов Олег Петрович": [STAT], "Зайцева Ирина Львовна": [ENG], "Иванов Пётр": [GEO, STAT]}
# a caption without a subject's word: only the sender tells it
CAPTION = "к пятнице: задачи с первого листа"


def test_the_teacher_is_found_in_latin_and_in_russian_forms():
    from planner.text.subjects import by_teacher

    assert by_teacher("Fyodor Shchukin", TEACHERS) == [GEO]
    assert by_teacher("задачи от Щукина", TEACHERS) == [GEO]
    assert by_teacher("Щукин Ф.П.", TEACHERS) == [GEO]
    assert by_teacher("Vera Belova", TEACHERS) == [ROWS]
    assert by_teacher("зубр и кочерга под дождём", TEACHERS) == []  # only a surname and its ending
    assert by_teacher("Petr Ivanov", TEACHERS) == [GEO, STAT]  # one teacher, two subjects: both


def _resolve(text, **kw):
    from planner.text.subjects import resolve

    return resolve(text, [*MYITMO, ENG], GLOSSARY, kw.pop("words", {}), teachers=TEACHERS,
                   senders=kw.pop("senders", {}), origin=kw.pop("origin", None), day=kw.pop("day", []))


def test_a_forward_s_subject_is_its_teacher_s():
    """The day has теорвер and English, no вычгем: the day would have been wrong."""
    assert _resolve(f"{CAPTION}\ntasks6.pdf", origin="Fyodor Shchukin", day=[ROWS, ENG]) == (GEO, [])


def test_the_day_of_a_class_never_decides_it_only_offers():
    assert _resolve(CAPTION, day=[ROWS]) == (None, [ROWS])
    assert _resolve(CAPTION, day=[ROWS, ENG]) == (None, [ROWS, ENG])


def test_a_teacher_of_two_subjects_offers_both_first():
    assert _resolve(CAPTION, origin="Petr Ivanov", day=[ROWS, ENG]) == (None, [GEO, STAT, ROWS])


def test_his_words_name_it_before_the_teacher_and_a_remembered_sender_after():
    assert _resolve("кр по стате", origin="Fyodor Shchukin") == (STAT, [])
    assert _resolve(CAPTION, origin="Канал курса", senders={"канал курса": GEO}) == (GEO, [])
    assert _resolve(CAPTION, origin="Канал курса", senders={"канал курса": "Матан"}) == (None, [])  # not his now


async def test_his_teachers_are_those_of_his_my_itmo_classes(env):
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title=f"{GEO} (практика)", topic="itmo",
                                    status=ItemStatus.ACTIVE, start_at=datetime(2026, 10, 20, 12, 0, tzinfo=MSK),
                                    meta={"source": "myitmo:2:2026-10-20", "teacher": "Щукин Фёдор Павлович"}))
    await lesson(env, f"{STAT} (лекция)")  # no teacher in my.itmo
    assert await subjects.teachers(env.ctx) == {"Щукин Фёдор Павлович": [GEO]}
    guess = await subjects.guess(env.ctx, CAPTION, origin="Fyodor Shchukin")
    assert guess.subject == GEO
    await subjects.remember_sender(env.ctx, "Канал курса", GEO)
    assert (await subjects.guess(env.ctx, CAPTION, origin="канал курса")).subject == GEO


async def test_a_forward_from_his_teacher_is_recorded_with_the_teacher_s_subject(env):
    from planner.services import capture

    await env.ctx.items.insert(Item(type=ItemType.EVENT, title=f"{GEO} (практика)", topic="itmo",
                                    status=ItemStatus.ACTIVE, start_at=datetime(2026, 10, 20, 12, 0, tzinfo=MSK),
                                    meta={"source": "myitmo:2:2026-10-20", "teacher": "Щукин Фёдор Павлович"}))
    env.llm.rules = {"задачи 6": {"type": "deadline", "title": "задачи 6", "date": "2026-10-28"}}
    src = make_msg(CAPTION, msg_id=804, topic="bot", forward_from="Fyodor Shchukin", kind="forward")
    (item,) = (await capture.record(env.ctx, src, "itmo", "задачи 6 до 28.10")).created
    assert (await env.ctx.items.get(item.id)).subject == GEO

