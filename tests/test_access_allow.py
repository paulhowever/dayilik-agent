"""The owner's whitelist: /allow @nick or an id lets that person in right after his /start, as if the owner
pressed «Пустить» — no card, the consent as usual; single-use, bound to the uid that used it."""

from datetime import timedelta

from planner.bot.handlers_core import NOT_YOURS
from planner.services import access as acc
from planner.services.access import allowlist
from tests.fakes import OWNER
from tests.test_access import UID, UID2, let_in, press, said, say, texts, to, env  # noqa: F401 - env: fixture

UID3 = 5550003


def cards(e) -> list[str]:
    return [m.text for m in to(e, OWNER) if "Заявка в планер" in (m.text or "")]


def all_texts(e) -> list[str]:
    return [getattr(m, "text", None) or "" for m in e.session.sends()]


async def listing(e) -> str:
    await say(e, OWNER, "/allow")
    return to(e, OWNER)[-1].text


# --- the owner's commands ---

async def test_allow_adds_lists_and_disallow_removes(env):  # noqa: F811
    await say(env, OWNER, "/allow @Test_Nick_A")
    assert "@test_nick_a" in to(env, OWNER)[-1].text
    await say(env, OWNER, f"/allow {UID3}")
    shown = await listing(env)
    assert "@test_nick_a — ждёт" in shown and f"{UID3} — ждёт" in shown
    await say(env, OWNER, "/disallow test_nick_a")
    shown = await listing(env)
    assert "test_nick_a" not in shown and str(UID3) in shown


async def test_allow_with_words_that_are_no_nick_adds_nothing(env):  # noqa: F811
    await say(env, OWNER, "/allow два слова")
    assert to(env, OWNER)[-1].text == allowlist.HOW
    assert await env.access.repo.allowed() == []
    assert (await listing(env)) == allowlist.EMPTY


async def test_a_guest_s_allow_is_not_his(env):  # noqa: F811
    await let_in(env)
    await say(env, UID, "/allow @test_nick_a")
    await say(env, UID, "/disallow @test_nick_a")
    assert texts(env, UID)[-2:] == [NOT_YOURS, NOT_YOURS]
    assert await env.access.repo.allowed() == []


# --- his /start ---

async def test_a_listed_nick_gets_in_without_a_card_any_case(env):  # noqa: F811
    await say(env, OWNER, "/allow @Test_Nick_A")
    await say(env, UID2, "/start", name="Гость", username="TEST_nick_a")
    assert cards(env) == []
    assert texts(env, UID2) == [said(acc.LET_IN_NO_APP)]  # as after «Пустить»: no «заявка ушла»
    assert env.access.users[UID2].status == "approved" and env.access.users[UID2].consent_at is None
    assert any("Гость" in t and "@TEST_nick_a" in t and "зашёл по белому списку" in t for t in all_texts(env))
    await press(env, UID2, "acc:yes")  # the consent is his as always
    assert env.access.users[UID2].active and env.ctx.tenants.get(UID2) is not None


async def test_a_listed_id_gets_in_without_a_nick(env):  # noqa: F811
    await say(env, OWNER, f"/allow {UID2}")
    await say(env, UID2, "/start", username=None)
    assert cards(env) == [] and env.access.users[UID2].status == "approved"


async def test_the_entry_is_used_once_and_bound_to_his_id(env):  # noqa: F811
    await say(env, OWNER, "/allow @test_nick_a")
    await say(env, UID2, "/start", name="Гость", username="test_nick_a")
    (entry,) = await env.access.repo.allowed()
    assert entry.used_by == UID2
    assert "@test_nick_a — зашёл Гость" in await listing(env)
    await say(env, OWNER, "/disallow @test_nick_a")  # used: it stays as the record of who came
    assert (await env.access.repo.allowed())[0].used_by == UID2
    await say(env, UID3, "/start", username="test_nick_a")  # the nick changed hands
    assert len(cards(env)) == 1 and env.access.users[UID3].status == "pending"


async def test_after_his_nick_changed_hands_a_returning_holder_asks_as_anyone(env):  # noqa: F811
    await say(env, OWNER, "/allow @test_nick_a")
    await say(env, UID2, "/start", username="test_nick_a")
    await press(env, OWNER, f"acc:rv:{UID2}")  # let in, never agreed: revoked — the row stays
    await say(env, UID2, "/start", username="other_nick_b")
    assert env.access.users[UID2].status == "blocked"
    await say(env, UID3, "/start", username="test_nick_a")
    assert len(cards(env)) == 1


async def test_no_place_left_is_the_usual_card_and_the_entry_waits(env):  # noqa: F811
    await env.ctx.kv.set("max_users", 1)  # the owner alone
    await say(env, OWNER, "/allow @test_nick_a")
    await say(env, UID2, "/start", username="test_nick_a")
    assert len(cards(env)) == 1 and env.access.users[UID2].status == "pending"
    assert (await env.access.repo.allowed())[0].used_by is None


async def test_someone_turned_away_before_gets_the_card(env, clock):  # noqa: F811
    await say(env, UID2, "/start", username="test_nick_a")
    await press(env, OWNER, f"acc:no:{UID2}")
    clock.set(clock.now() + timedelta(days=acc.REJECT_DAYS, hours=1))
    await say(env, OWNER, "/allow @test_nick_a")
    await say(env, UID2, "/start", username="test_nick_a")
    assert len(cards(env)) == 2 and env.access.users[UID2].status == "pending"
    assert (await env.access.repo.allowed())[0].used_by is None


async def test_no_nick_does_not_match_a_nick_entry(env):  # noqa: F811
    await say(env, OWNER, "/allow @test_nick_a")
    await say(env, UID2, "/start", username=None)
    assert len(cards(env)) == 1 and env.access.users[UID2].status == "pending"


async def test_the_owner_s_line_waits_out_his_quiet_hours(env, clock):  # noqa: F811
    await say(env, OWNER, "/allow @test_nick_a")
    clock.set(clock.now().replace(hour=1))
    await say(env, UID2, "/start", username="test_nick_a")
    assert env.access.users[UID2].status == "approved"
    assert not any("белому списку" in t for t in all_texts(env))
