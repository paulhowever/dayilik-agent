"""core.housekeeping: old rows of the tables that only grow go; the plan, the history and /undo stay."""

from datetime import timedelta

import pytest

from planner.scheduler import CORE_JOBS
from planner.services.housekeeping import housekeeping
from tests.fakes import CHAT, OWNER, make_env

GUEST = 777


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, calendar=False, data_dir=str(tmp_path))
    return e


def ago(env, **delta) -> str:
    return (env.ctx.clock.now() - timedelta(**delta)).isoformat()


async def count(env, table: str) -> int:
    return await env.ctx.db.fetchval(f"SELECT COUNT(*) FROM {table}")


async def turn(env, chat_id: int, when: str) -> None:
    await env.ctx.db.execute("INSERT INTO assistant_turns (chat_id, thread_id, role, text, created_at)"
                             " VALUES (?, NULL, 'user', 'q', ?)", (chat_id, when))


def test_the_job_is_scheduled_daily():
    job = next(j for j in CORE_JOBS if j.id == "core.housekeeping")
    assert job.schedule == "04:30"


async def test_assistant_turns_guests_after_a_day_owner_after_a_week(env):
    await turn(env, GUEST, ago(env, hours=30))  # old guest question: gone
    await turn(env, GUEST, ago(env, hours=2))
    await turn(env, CHAT, ago(env, days=3))  # the owner's talk stays for a week
    await turn(env, CHAT, ago(env, days=8))
    assert (await housekeeping(env.ctx))["assistant_turns"] == 2
    assert await count(env, "assistant_turns") == 2


async def test_only_old_sent_reminders_go(env):
    db = env.ctx.db
    for sent, due in [(1, ago(env, days=40)), (1, ago(env, days=5)), (0, ago(env, days=60))]:
        await db.execute("INSERT INTO reminders (chat_id, text, due_at, sent, created_at) VALUES (?, 'x', ?, ?, ?)",
                         (CHAT, due, sent, due))
    assert (await housekeeping(env.ctx))["reminders"] == 1
    assert await count(env, "reminders") == 2  # an unsent one stays, however old


async def test_old_pending_inputs_and_proactive_log_go(env):
    db = env.ctx.db
    for n, when in enumerate([ago(env, days=20), ago(env, days=1)]):
        await db.execute("INSERT INTO pending_inputs (chat_id, prompt_msg_id, kind, payload, created_at)"
                         " VALUES (?, ?, 'time', '{}', ?)", (CHAT, n, when))
    for day in ((env.ctx.clock.today() - timedelta(days=100)).isoformat(), env.ctx.clock.today().isoformat()):
        await db.execute("INSERT INTO proactive_log (ts, day, kind, sent) VALUES (?, ?, 'k', 1)", (day, day))
    removed = await housekeeping(env.ctx)
    assert (removed["pending_inputs"], removed["proactive_log"]) == (1, 1)
    assert (await count(env, "pending_inputs"), await count(env, "proactive_log")) == (1, 1)


async def test_handled_replies_go_with_old_messages_but_the_messages_stay(env):
    db = env.ctx.db
    for msg_id, when in [(1, ago(env, days=120)), (2, ago(env, days=2))]:
        await db.execute("INSERT INTO messages (chat_id, msg_id, date, kind, text) VALUES (?, ?, ?, 'text', 'привет')",
                         (CHAT, msg_id, when))
        await db.execute("INSERT INTO handled_replies (chat_id, msg_id) VALUES (?, ?)", (CHAT, msg_id))
    assert (await housekeeping(env.ctx))["handled_replies"] == 1
    assert await count(env, "handled_replies") == 1
    assert await count(env, "messages") == 2
    assert await count(env, "messages_fts") == 2  # history questions keep working


async def test_captures_older_than_90_days_go(env):
    for when in (ago(env, days=91), ago(env, days=5)):
        await env.ctx.db.execute(
            "INSERT INTO captures (chat_id, src_msg_id, src_topic, src_date, topic, lines, text, state, created_at)"
            " VALUES (?, 1, 'bot', ?, 'summary', 'x', 'x', 'recorded', ?)", (CHAT, when, when))
    assert (await housekeeping(env.ctx))["captures"] == 1
    assert await count(env, "captures") == 1


async def test_a_second_run_is_a_noop(env):
    await turn(env, GUEST, ago(env, days=5))
    assert await housekeeping(env.ctx) == {"assistant_turns": 1}
    assert await housekeeping(env.ctx) == {}


async def test_the_owner_private_chat_counts_as_the_owner(env):
    await turn(env, OWNER, ago(env, days=3))
    assert await housekeeping(env.ctx) == {}


def _llm(**kw):
    from planner.clock import Clock
    from planner.config import Settings
    from planner.llm import build_llm

    return build_llm(Settings(_env_file=None, **kw), None, Clock("Europe/Moscow"))  # type: ignore[arg-type]


def test_a_key_alone_changes_nothing_until_llm_order_says_so():
    from planner.llm import GigaChatProvider
    from planner.llm.anthropic_provider import AnthropicProvider

    llm = _llm(gigachat_auth_key="G", anthropic_api_key="A")
    assert llm.paid_order == ["gigachat"]
    assert isinstance(llm.providers["gigachat"], GigaChatProvider)
    assert isinstance(llm.providers["anthropic"], AnthropicProvider)


def test_llm_order_picks_claude_alone_or_with_gigachat_behind_it():
    assert _llm(gigachat_auth_key="G", anthropic_api_key="A", llm_order="anthropic").paid_order == ["anthropic"]
    assert _llm(gigachat_auth_key="G", anthropic_api_key="A", llm_order="anthropic,gigachat").paid_order == [
        "anthropic", "gigachat"]


def test_an_order_naming_a_provider_without_a_key_falls_back_to_the_ones_that_exist():
    assert _llm(gigachat_auth_key="G", llm_order="anthropic").paid_order == ["gigachat"]


def test_no_keys_no_providers():
    assert _llm().providers == {}


async def test_turns_repo_reads_one_dialog_oldest_first(env):
    turns = env.ctx.turns
    for n in range(4):
        await turns.add(GUEST, None, "user" if n % 2 == 0 else "assistant", f"t{n}")
    await turns.add(GUEST, 5, "user", "other thread")
    since = env.ctx.clock.now() - timedelta(hours=1)
    assert await turns.recent(GUEST, None, since, 3) == [("assistant", "t1"), ("user", "t2"), ("assistant", "t3")]


def test_the_gateway_base_url_goes_from_settings_to_the_provider():
    llm = _llm(anthropic_api_key="A", anthropic_base_url="https://ai-gateway.vercel.sh")
    assert llm.providers["anthropic"].base_url == "https://ai-gateway.vercel.sh"  # type: ignore[attr-defined]
