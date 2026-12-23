"""links feature: hh.ru vacancy cards, the funnel and interviews in the calendar (hh API mocked).

The bot does not read work and it: a vacancy link reaches the links feature the way it does in
production, as news written to «бот» that capture files into work or it (planner/services/capture.py), and the
card, the funnel buttons and the interview prompt are all in «бот»."""

from datetime import datetime, timezone

import httpx
import pytest
from aiogram.types import ForceReply, Message, Update, User

from planner.features.links import LinksFeature, work
from planner.features.links.handlers import button
from planner.models import ItemStatus, ItemType
from tests.fakes import CHAT, OWNER, make_env, wired
from tests.test_capture import BOT, FORUM, news, send

VACANCY = {
    "id": "123",
    "name": "Python-разработчик (junior)",
    "employer": {"name": "ООО «Ромашка»"},
    "salary": {"from": 150000, "to": 200000, "currency": "RUR", "gross": False},
    "key_skills": [{"name": "Python"}, {"name": "FastAPI"}, {"name": "PostgreSQL"}],
    "snippet": None,
}


@pytest.fixture
def hh():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/vacancies/123":
            return httpx.Response(200, json=VACANCY)
        if request.url.path == "/vacancies/456":
            return httpx.Response(200, json={
                "name": "Стажёр", "employer": {"name": "Банк"}, "salary": None, "key_skills": [],
                "snippet": {"requirement": "Знание <highlighttext>SQL</highlighttext>"},
            })
        return httpx.Response(500)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client.requests = requests
    return client


@pytest.fixture
async def env(db, clock, hh, tmp_path):
    e = await make_env(db, clock, features=[LinksFeature(http=hh)], data_dir=str(tmp_path))
    await e.ctx.topics.upsert(BOT, "бот")
    e.hh = hh
    async with wired(e):
        yield e


def vacancy_cards(env):
    return [s for s in env.tg.sent if any(b.startswith("l:vac:") for b in s.buttons())]


async def edit(env, text, *, msg_id):
    """The owner edits his message in «бот» (aiogram sends it as edited_message)."""
    env.n += 1
    edited_at = int(datetime(2026, 10, 16, 9, 5, tzinfo=timezone.utc).timestamp())
    message = Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc), chat=FORUM,
                      from_user=User(id=OWNER, is_bot=False, first_name="P"), text=text, message_thread_id=BOT,
                      is_topic_message=True, edit_date=edited_at)
    await env.dp.feed_update(env.bot, Update(update_id=env.n, edited_message=message))


async def test_a_vacancy_link_written_to_the_bot_gives_a_card_and_no_plan_line(env):
    env.llm.responses["assistant"] = news(topic="work", lines="")
    await send(env, "https://spb.hh.ru/vacancy/123?from=share_android", msg_id=1)
    assert await env.ctx.items.by_source(CHAT, 1) == [] and not any(c[0] == "parse" for c in env.llm.calls)
    (req,) = env.hh.requests
    assert str(req.url) == "https://api.hh.ru/vacancies/123"
    assert req.headers["User-Agent"] == "planner-bot/0.1 (personal)"

    (card,) = env.tg.sent  # the card only: no answer, no receipt, nothing in work itself
    assert card in vacancy_cards(env) and card.reply_to == 1 and card.thread_id == BOT
    assert card.text.split("\n") == [
        "💼 <b>Python-разработчик (junior)</b>",
        "🏢 ООО «Ромашка»",
        "💰 от 150 000 до 200 000 ₽",
        "📋 Python, FastAPI, PostgreSQL",
        '<a href="https://hh.ru/vacancy/123">hh.ru/vacancy/123</a>',
        "Статус: новая",
    ]
    vac = await work.get_by_hh(env.ctx, "123")
    assert card.buttons() == [f"l:vac:{vac.id}:applied", f"l:vac:{vac.id}:interview",
                              f"l:vac:{vac.id}:offer", f"l:vac:{vac.id}:rejected"]
    assert (vac.title, vac.company, vac.status) == ("Python-разработчик (junior)", "ООО «Ромашка»", "new")

    # the same link written again is the same vacancy: its card again, one row, no second fetch
    await send(env, "https://hh.ru/vacancy/123", msg_id=2)
    assert len(env.hh.requests) == 1 and len(vacancy_cards(env)) == 2
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM vacancies") == 1


async def test_a_link_with_text_is_a_note_with_a_card_and_an_edit_makes_no_second_card(env):
    env.llm.rules = {"откликнуться": {"type": "deadline", "date": "2026-10-23"}}
    env.llm.responses["assistant"] = news(topic="it", lines="")  # a note topic keeps the whole message
    await send(env, "откликнуться до пт hh.ru/vacancy/456", msg_id=3)
    (item,) = await env.ctx.items.by_source(CHAT, 3)
    assert (item.type, item.topic, item.status) == (ItemType.DEADLINE, "it", ItemStatus.ACTIVE)
    (card,) = vacancy_cards(env)
    assert "💰 з/п не указана" in card.text and "📋 Знание SQL" in card.text and card.reply_to == 3

    # he edits the message: the line is read again, the vacancy is not fetched or shown twice
    await edit(env, "откликнуться до пт hh.ru/vacancy/456 срочно", msg_id=3)
    assert len(env.hh.requests) == 1 and len(vacancy_cards(env)) == 1


async def test_api_failure_still_saves_the_link(env):
    env.llm.responses["assistant"] = news(topic="work", lines="")
    await send(env, "глянуть https://hh.ru/vacancy/999", msg_id=4)
    (note,) = await env.ctx.items.by_source(CHAT, 4)
    assert (note.type, note.topic) == (ItemType.NOTE, "work")
    (card,) = vacancy_cards(env)
    assert card.text.startswith("💼 <b>Вакансия 999</b>") and "hh.ru не ответил" in card.text
    assert (await work.get_by_hh(env.ctx, "999")).url == "https://hh.ru/vacancy/999"


async def test_regex_needs_hh_domain():
    assert work.HH_RE.search("https://rostov.hh.ru/vacancy/77").group(1) == "77"
    assert work.HH_RE.search("notreallyhh.ru/vacancy/77") is None
    assert work.HH_RE.search("https://hh.ru/employer/77") is None


async def _vacancies(env):
    """Both vacancies written to «бот» as news for work; their cards are in «бот»."""
    env.llm.responses["assistant"] = news(topic="work", lines="")
    await send(env, "https://hh.ru/vacancy/123", msg_id=1)
    await send(env, "https://hh.ru/vacancy/456", msg_id=2)
    first, second = vacancy_cards(env)
    return first, second, await work.get_by_hh(env.ctx, "123"), await work.get_by_hh(env.ctx, "456")


async def test_funnel_transitions_and_counts(env):
    first, second, v1, v2 = await _vacancies(env)

    assert await button(env.ctx, f"l:vac:{v1.id}:applied", chat_id=CHAT, thread_id=BOT,
                        msg_id=first.msg_id) == "Статус: отклик"
    assert "Статус: отклик" in env.tg.messages[first.msg_id].text
    await button(env.ctx, f"l:vac:{v1.id}:offer", chat_id=CHAT, thread_id=BOT, msg_id=first.msg_id)
    await button(env.ctx, f"l:vac:{v2.id}:rejected", chat_id=CHAT, thread_id=BOT, msg_id=second.msg_id)
    assert (await work.get(env.ctx, v1.id)).status == "offer"

    text = await work.funnel_text(env.ctx)
    assert "новая: 0 · отклик: 0 · собес: 0 · оффер: 1 · отказ: 1" in text
    assert '<a href="https://hh.ru/vacancy/123">Python-разработчик (junior)</a> — ООО «Ромашка» · оффер' in text
    assert "Стажёр" not in text  # rejected ones are not active
    assert await button(env.ctx, "l:vac:999:offer", chat_id=CHAT, thread_id=BOT, msg_id=1) == "Вакансия не найдена"


async def test_interview_prompt_reply_creates_calendar_event_with_alarms(env):
    env.llm.responses["assistant"] = news(topic="work", lines="")
    await send(env, "https://hh.ru/vacancy/123", msg_id=5)
    (card,) = vacancy_cards(env)
    vac = await work.get_by_hh(env.ctx, "123")
    toast = await button(env.ctx, f"l:vac:{vac.id}:interview", chat_id=CHAT, thread_id=BOT, msg_id=card.msg_id)
    assert toast == "Жду дату и время"
    prompt = env.tg.sent[-1]
    assert prompt.text == work.INTERVIEW_PROMPT and isinstance(prompt.kb, ForceReply)
    assert prompt.reply_to == card.msg_id and prompt.thread_id == BOT

    await send(env, "когда-нибудь", msg_id=6, reply_to=prompt.msg_id)
    assert env.tg.sent[-1].text == work.INTERVIEW_HINT  # still waiting

    await send(env, "21.10 в 15:00", msg_id=7, reply_to=prompt.msg_id)
    vac = await work.get(env.ctx, vac.id)
    item = await env.ctx.items.get(vac.item_id)
    assert vac.status == "interview"
    assert (item.title, item.topic, item.status) == ("Собес: ООО «Ромашка»", "work", ItemStatus.ACTIVE)
    assert (item.start_at.day, item.start_at.hour, item.all_day) == (21, 15, False)
    assert item.source_msg_id == 5  # the week board links the interview to the vacancy post
    ics = env.cal.events[item.calendar_uid].replace("\r\n ", "")
    assert any(line.startswith("DTSTART;TZID=") and line.endswith(":20261021T150000") for line in ics.split("\r\n"))
    assert "TRIGGER:-P1D" in ics and "TRIGGER:-PT2H" in ics
    assert "Повторить: Python\\, FastAPI\\, PostgreSQL" in ics
    assert "📅 Собес: ООО «Ромашка»: ср, 21 окт, 15:00 — в календаре" in env.tg.messages[prompt.msg_id].text
    assert await env.ctx.pending.get(CHAT, prompt.msg_id) is None
    assert await env.ctx.items.by_source(CHAT, 7) == []  # the reply did not become a card or a note

    # rescheduling moves the same event
    await button(env.ctx, f"l:vac:{vac.id}:interview", chat_id=CHAT, thread_id=BOT, msg_id=card.msg_id)
    await send(env, "22.10 11:00", msg_id=8, reply_to=env.tg.sent[-1].msg_id)
    moved = await env.ctx.items.get(item.id)
    assert (moved.start_at.day, moved.start_at.hour) == (22, 11)
    # the interview's own event and its «Занят» block in «Занятость», both moved
    assert sorted(env.cal.calendar_of.values(), key=str) == [None, "Занятость"]
    assert all("20261022T110000" in ics for ics in env.cal.events.values())


def test_parse_when_variants():
    from datetime import date

    today = date(2026, 10, 16)
    day, ti = work.parse_when("завтра 11:00", today)
    assert day == date(2026, 10, 17) and ti.start.hour == 11
    day, ti = work.parse_when("пт 14:30-15:30", today)
    assert day == date(2026, 10, 16) and (ti.start.minute, ti.end.hour) == (30, 15)
    day, ti = work.parse_when("23 окт", today)
    assert day == date(2026, 10, 23) and ti.all_day
    assert work.parse_when("15:00", today) is None
