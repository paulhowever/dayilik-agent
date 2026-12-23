"""The words of a guest's line in /users — «первая запись», «со сроком N»,
«утр N», «приложение: N дн.» — counted from his usage_events and the day of his «Согласен» only; two events with no
content, capture:dated and app:open; the terms name the days the app was opened."""

from datetime import datetime, timedelta

from planner.services import access as acc
from planner.services.access.decisions import tell_terms
from tests.test_access import UID, env, let_in, say, texts  # noqa: F401 - env: a fixture
from tests.test_capture import env as cap_env  # noqa: F401 - a fixture
from tests.test_capture import CHAT, DZ, news, send
from tests.test_webapp_api import UID as WEB_UID
from tests.test_webapp_api import tma, web  # noqa: F401 - web: a fixture
from tests.fakes import OWNER


async def clean(env):  # noqa: F811
    t = await let_in(env)
    await t.db.execute("DELETE FROM usage_events")  # the consent itself noted buttons: start from a clean slate
    return t


async def note(t, when: datetime, kind: str, key: str) -> None:
    await t.db.execute("INSERT INTO usage_events (at, kind, key) VALUES (?, ?, ?)", (when.isoformat(), kind, key))


def guest_rows(text: str) -> list[str]:
    return [line.strip() for line in text.split("\n") if line.startswith("   ")]


async def test_a_first_record_on_the_day_of_entry(env, clock):  # noqa: F811
    t = await clean(env)
    await note(t, clock.now(), "capture", "recorded")
    text, _ = await env.access.users_view()
    assert "первая запись: в день входа" in guest_rows(text)


async def test_a_first_record_on_the_third_day(env, clock):  # noqa: F811
    t = await clean(env)
    clock.set(clock.now() + timedelta(days=2))
    await note(t, clock.now(), "capture", "recorded")
    await note(t, clock.now() + timedelta(hours=1), "capture", "recorded")
    text, _ = await env.access.users_view()
    assert "первая запись: на 3-й день" in guest_rows(text)


async def test_no_record_says_no_and_the_line_is_there(env):  # noqa: F811
    await clean(env)
    text, _ = await env.access.users_view()
    assert guest_rows(text) == ["первая запись: нет"]


async def test_dated_mornings_and_app_days_in_the_line_without_changing_the_rest(env, clock):  # noqa: F811
    t = await clean(env)
    now = clock.now()
    for d in (0, 1):
        await note(t, now - timedelta(days=d), "capture", "recorded")
    await note(t, now, "capture", "dated")  # one of the two had a date
    for d in (1, 2, 3):
        await note(t, now - timedelta(days=d), "brief", "morning")
    for d in (0, 4, 4, 6):  # two opens on day 4: one day; days 4 and 6 have no deed
        await note(t, now - timedelta(days=d), "app", "open")
    text, _ = await env.access.users_view()
    assert ("за 14 дн.: дней с делом 2, записей 2, со сроком 1, «Не то»/undo 0, вопросов 0, утр 3, "
            "приложение: 3 дн.") in guest_rows(text)


async def counted(ctx, key: str) -> int:
    return int(await ctx.db.fetchval(
        "SELECT COUNT(*) FROM usage_events WHERE kind = 'capture' AND key = ?", (key,)) or 0)


async def test_a_guests_dated_record_notes_dated_an_undated_one_does_not(env):  # noqa: F811
    t = await clean(env)
    t.llm.rules = dict(DZ)
    t.llm.responses["assistant"] = news()  # «дз вычгем до 24.11»: the model dated it
    await say(env, UID, "выложили дз по вычгему до 24.11")
    assert (await counted(t, "recorded"), await counted(t, "dated")) == (1, 1)
    t.llm.responses["assistant"] = news(lines="купить кабель")
    await say(env, UID, "купить кабель")
    assert (await counted(t, "recorded"), await counted(t, "dated")) == (2, 1)


async def test_the_owners_dated_record_notes_no_dated(cap_env):  # noqa: F811
    """His /status top would lose a line to an event only a guest's /users line reads."""
    cap_env.llm.responses["assistant"] = news()
    await send(cap_env, "выложили дз по вычгему до 24.11", msg_id=202)
    (item,) = await cap_env.ctx.items.by_source(CHAT, 202)
    assert item.start_at is not None
    assert (await counted(cap_env.ctx, "recorded"), await counted(cap_env.ctx, "dated")) == (1, 0)


async def test_the_app_open_is_noted_for_a_guest_only(web):  # noqa: F811
    async def opens(ctx) -> int:
        return int(await ctx.db.fetchval(
            "SELECT COUNT(*) FROM usage_events WHERE kind = 'app' AND key = 'open'") or 0)

    assert (await web.client.get("/api/me", headers=tma(WEB_UID))).status == 200
    assert (await web.client.get("/api/me", headers=tma(OWNER))).status == 200
    assert await opens(web.guest) == 1 and await opens(web.ctx) == 0


def test_the_terms_name_the_days_the_app_was_opened():
    counters = next(p for p in acc.CONSENT_FULL.split("\n") if p.startswith("• <b>Счётчики.</b>"))
    assert "открывал приложение" in counters and acc.TERMS == 3
    assert "открывал приложение" in acc.TERMS_NEWS_APP and acc.TERMS_NEWS_APP.startswith("Новое в условиях:")
    for said in (counters, acc.TERMS_NEWS_APP):  # every new word of his /users line, by name
        assert "со сроком" in said and "утренних" in said and "первое дело" in said, said


async def test_one_who_agreed_under_the_second_terms_gets_one_line_once(env):  # noqa: F811
    t = await let_in(env)
    await t.kv.set(acc.TERMS_SEEN, 2)
    n = len(texts(env, UID))
    await tell_terms(env.access, t)
    await tell_terms(env.access, t)
    assert texts(env, UID)[n:] == [await env.access.named_text(acc.TERMS_NEWS_APP)]
