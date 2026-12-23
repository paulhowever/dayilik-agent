"""The terms tell what is counted and capped: a «Счётчики» point and a «фото и файлы»
point in both consents, the caps read from the owner's settings; a guest who agreed before them gets one line, once."""

import re

from planner.features.media.files import IMAGE_LIMIT, MB
from planner.services import access as acc
from planner.settings import default_of
from tests.fakes import OWNER
from tests.test_access import (  # noqa: F401 - env: a fixture
    UID, env, let_in, press, say, texts, to)
from tests.test_access_letin import here
from tests.test_access_menu import with_menu
from tests.test_access_welcome import restarted

BOTH = f"{acc.TERMS_NEWS}\n\n{acc.TERMS_NEWS_APP}"


def test_both_consents_say_what_is_counted_and_what_is_capped():
    for text in (acc.CONSENT, acc.CONSENT_FULL):
        assert "по трём и больше людям" in text and "после /forget" in text and "не тексты" in text.casefold()
        assert "{messages} сообщений" in text and "{files} фото или файлов" in text
        assert f"PDF — до {IMAGE_LIMIT // MB} МБ" in text
    points = [line for line in acc.CONSENT_FULL.split("\n") if line.startswith("• ")]
    labels = [m.group(1) if (m := re.match(r"• <b>([^.<]+)\.</b> \S", p)) else None for p in points]
    assert labels == ["Сервер", "Модель", "Счётчики", "Фото и файлы", "Удаление"]


def test_no_cap_is_a_number_written_into_the_texts():
    for what in ("guest_daily_messages", "guest_daily_files"):
        number = str(default_of(what))
        for text in (acc.CONSENT, acc.CONSENT_FULL, acc.TERMS_NEWS, *acc.CONSENT_POINTS):
            assert not re.search(rf"\b{number}\b", text)


async def test_the_caps_come_from_the_owners_settings(env):  # noqa: F811
    await env.ctx.kv.set("guest_daily_messages", 120)
    await env.ctx.kv.set("guest_daily_files", 7)
    for text in (acc.CONSENT, acc.CONSENT_FULL, acc.TERMS_NEWS):
        said = await env.access.named_text(text)
        assert "до 120 сообщений" in said and "7 фото или файлов" in said and "{" not in said


async def test_a_new_guest_reads_the_caps_in_the_chats_consent(env):  # noqa: F811
    await env.ctx.kv.set("guest_daily_files", 4)
    with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    await here(env)  # «Здесь, в чате»: the invitation becomes the consent
    assert "4 фото или файлов" in env.session.named("EditMessageText")[-1].text


async def test_a_guest_who_agreed_before_gets_the_line_once_across_restarts(env):  # noqa: F811
    t = await let_in(env)
    await t.kv.set(acc.TERMS_SEEN, None)  # he agreed under the old terms
    n = len(to(env, UID))
    await restarted(env)
    news = await env.access.named_text(BOTH)  # the terms before 2: both changes' lines, one message
    assert texts(env, UID)[n:] == [news]
    await restarted(env)
    await restarted(env)
    assert texts(env, UID)[n:] == [news]


async def test_a_new_guest_never_gets_the_line(env):  # noqa: F811
    await let_in(env)
    await restarted(env)
    assert all("Новое в условиях" not in t for t in texts(env, UID))


async def test_the_line_waits_out_his_quiet_hours_and_still_comes_once(env, clock):  # noqa: F811
    t = await let_in(env)
    await t.kv.set(acc.TERMS_SEEN, None)
    clock.set(clock.now().replace(hour=4, minute=45))  # his quiet hours, as after the night's deploy
    n = len(to(env, UID))
    await restarted(env)
    t = await restarted(env)
    assert len(to(env, UID)) == n
    clock.set(clock.now().replace(hour=8, minute=1))
    await t.notifier.flush_outbox()
    t = await restarted(env)
    await t.notifier.flush_outbox()
    assert texts(env, UID)[n:] == [await env.access.named_text(BOTH)]


async def test_the_owners_restart_sends_him_no_such_line(env):  # noqa: F811
    await let_in(env)
    await restarted(env)
    assert all("Новое в условиях" not in t for t in texts(env, env.ctx.owner.id))
