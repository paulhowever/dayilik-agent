"""Token accounting per day and model, the 402 on every pool and /status."""

from datetime import timedelta

import httpx
import pytest

from planner.bot.handlers_core import status_answer
from planner.llm import LLM, GigaChatProvider, LLMError, LLMRequest
from planner.llm.base import PoolExhausted
from planner.repo import UsageRepo
from planner.services import assistant, capture
from tests.fakes import make_env, make_msg
from tests.test_gigachat import FakeGiga, provider


def _llm(db, clock, providers, limit=300):
    return LLM(providers={p.name: p for p in providers}, usage=UsageRepo(db), clock=clock,
               paid_daily_limit=limit)


def _no_pools() -> GigaChatProvider:
    def handler(request):
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "t", "expires_at": 2_000_000_000})
        return httpx.Response(402, json={"message": "Payment Required"})

    return GigaChatProvider("KEY", model="GigaChat-3-Ultra", fallback_models=("GigaChat-2-Max",),
                            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                            now=lambda: 1_900_000_000.0)


class Backup:
    name = "backup"
    paid = True

    async def complete(self, req: LLMRequest):
        return {"ok": "backup"}


async def test_tokens_are_counted_per_day_and_model(db, clock):
    llm = _llm(db, clock, [provider(FakeGiga())])
    await llm.complete("parse", {"required": []}, "text", system="s", content="a")
    await llm.complete("assistant", {"required": []}, "text", system="s", content="b", model="GigaChat-2-Pro")
    await llm.complete("parse", {"required": []}, "text", system="s", content="c")
    tokens = await llm.usage.tokens_between(clock.today(), clock.today())
    assert tokens == {"GigaChat-2-Max": (240, 60), "GigaChat-2-Pro": (120, 30)}
    assert await llm.usage.task_tokens(clock.today(), "assistant") == 150


async def test_a_truncated_answer_still_counts_its_tokens(db, clock):
    llm = _llm(db, clock, [provider(FakeGiga(finish="length"))])
    with pytest.raises(LLMError, match="truncated"):
        await llm.complete("parse", {"required": []}, "text", system="s", content="a")
    assert await llm.usage.tokens_between(clock.today(), clock.today()) == {"GigaChat-2-Max": (120, 30)}


async def test_every_empty_pool_is_a_public_error(db, clock):
    giga = _no_pools()
    llm = _llm(db, clock, [giga])
    with pytest.raises(PoolExhausted):
        await llm.complete("parse", {"required": []}, "text", system="s", content="a")
    assert giga.exhausted == {"GigaChat-3-Ultra", "GigaChat-2-Max"}


async def test_empty_pools_fall_through_to_the_next_paid_provider(db, clock):
    llm = LLM(providers={"gigachat": _no_pools(), "backup": Backup()}, usage=UsageRepo(db),
              clock=clock, paid_daily_limit=300, paid_order=["gigachat", "backup"])
    assert await llm.complete("parse", {"required": []}, "text", system="s", content="a") == {"ok": "backup"}


async def test_parse_with_empty_pools_keeps_lines_and_says_so_once_in_the_bot_topic(db, clock):
    env = await make_env(db, clock)
    await env.ctx.topics.upsert(90, "бот")
    env.llm.fail = PoolExhausted("402")
    await env.ctx.intake.handle_message(make_msg("лаба"))
    await env.ctx.intake.handle_message(make_msg("дз", msg_id=2))
    notices = [s for s in env.tg.sent if "кончились токены" in s.text]
    assert len(notices) == 1 and notices[0].thread_id == 90
    assert sorted(i.title for i in await env.ctx.items.query()) == ["дз", "лаба"]


async def test_the_empty_pools_notice_goes_to_the_bot_topic_of_the_setting(db, clock):
    env = await make_env(db, clock)
    await env.ctx.topics.upsert(90, "бот")
    await env.ctx.topics.upsert(95, "болталка", "chat")
    await env.ctx.kv.set("bot_topic", "chat")
    env.llm.fail = PoolExhausted("402")
    await env.ctx.intake.handle_message(make_msg("лаба"))
    (notice,) = [s for s in env.tg.sent if "кончились токены" in s.text]
    assert notice.thread_id == 95


async def test_assistant_says_the_pools_are_empty(db, clock, tmp_path):
    env = await make_env(db, clock, data_dir=str(tmp_path))
    env.llm.fail = PoolExhausted("402")
    text = await assistant.answer(env.ctx, "привет", chat_id=1, thread_id=None)
    assert "кончились токены" in text


async def test_status_shows_calls_tokens_and_empty_pools(db, clock):
    env = await make_env(db, clock)
    giga = _no_pools()
    giga.exhausted.add("GigaChat-3-Ultra")
    env.ctx.llm.providers = {"gigachat": giga}
    await env.ctx.usage.incr(clock.today(), "gigachat")
    await env.ctx.usage.add_tokens(clock.today(), "GigaChat-2-Max", 12000, 3456)
    await env.ctx.usage.add_tokens(clock.today() - timedelta(days=4), "GigaChat-2-Max", 1000, 0)
    text = await status_answer(env.ctx)
    assert "1 из 300 вызовов (gigachat 1)" in text
    assert "GigaChat-2-Max: 15 456 (вход 12 000, выход 3 456)" in text
    assert "GigaChat-2-Max: 16 456" in text  # the week
    assert "Пусты пулы: GigaChat-3-Ultra" in text


async def test_status_shows_the_deployed_version_and_a_rollback(db, clock, tmp_path):
    env = await make_env(db, clock, data_dir=str(tmp_path))
    assert "Версия" not in await status_answer(env.ctx)  # run locally: no deploy files
    (tmp_path / ".version").write_text("2026.10.31-7 1a2b3c4 reminds: the owner's store <ignored>\n")
    text = await status_answer(env.ctx)
    assert "Версия: 2026.10.31-7 (1a2b3c4) — reminds: the owner's store &lt;ignored&gt;" in text
    (tmp_path / ".pinned").write_text("2026.10.31-7\n")
    assert "⏪ откат, автодеплой на паузе" in await status_answer(env.ctx)


async def test_assistant_notes_are_a_short_tail_unless_the_talk_is_about_ideas(db, clock, tmp_path):
    env = await make_env(db, clock, data_dir=str(tmp_path))
    for n in range(8):  # ideas written to «бот», which capture files into it
        await capture.record(env.ctx, make_msg(f"заметка {n} " + "слово " * 60, msg_id=400 + n, thread_id=90,
                                               topic="bot"), "it", "")
    short = await assistant.notes_text(env.ctx)
    assert short is not None and short.count("\n- [it") == 5
    assert all(len(line) < 230 for line in short.splitlines())
    full = await assistant.notes_text(env.ctx, full=True)
    assert full is not None and full.count("\n- [it") == 8


# --- the GigaChat context cache (X-Session-ID, precached_prompt_tokens) --------------------------------------

async def test_every_call_names_its_session_by_task_and_day(db, clock):
    fake = FakeGiga()
    llm = _llm(db, clock, [provider(fake)])
    await llm.complete("assistant", {"required": []}, "text", system="s", content="a")
    await llm.complete("parse", {"required": []}, "text", system="s", content="b", session="custom")
    chats = [r for r in fake.requests if r.url.path.endswith("/chat/completions")]
    assert [r.headers.get("X-Session-ID") for r in chats] == ["dayilik-assistant-2026-10-16", "custom"]


async def test_a_refused_session_header_is_dropped_not_the_call(db, clock):
    fake = FakeGiga()
    fake.session_status = 400
    giga = provider(fake)
    llm = _llm(db, clock, [giga])
    assert await llm.complete("parse", {"required": []}, "text", system="s", content="a") == {"ok": True}
    await llm.complete("parse", {"required": []}, "text", system="s", content="b")
    chats = [r for r in fake.requests if r.url.path.endswith("/chat/completions")]
    assert ["X-Session-ID" in r.headers for r in chats] == [True, False, False]  # refused once: off until restart


async def test_a_request_refused_without_the_header_too_keeps_the_sessions(db, clock):
    fake = FakeGiga(chat_status=422)  # the request itself is refused (a schema, a size), not the header
    giga = provider(fake)
    with pytest.raises(LLMError):
        await giga.complete(LLMRequest("parse", "s", "a", {"required": []}, session="s"))
    assert giga.sessions is True


async def test_the_assistant_prompt_variants_get_their_own_sessions(db, clock):
    env = await make_env(db, clock)
    await env.ctx.topics.upsert(90, "бот")
    env.llm.responses["assistant"] = lambda content: {"text": "привет", "action": "none", "action_arg": "",
                                                       "tool": "none", "tool_query": "", "tool_topic": "",
                                                       "tool_from": "", "tool_to": ""}
    await assistant.answer(env.ctx, "привет", chat_id=1, thread_id=90)
    await assistant._complete(env.ctx, "привет", [], quoted=None, capture_on=True)
    sessions = [r.session for r in env.llm.requests if r.task == "assistant"]
    assert sessions == ["dayilik-assistant-2026-10-16", "dayilik-assistant-capture-2026-10-16"]


async def test_a_request_without_a_session_sends_no_header(db, clock):
    fake = FakeGiga()
    await provider(fake).complete(LLMRequest("parse", "s", "a", {"required": []}))
    [chat] = [r for r in fake.requests if r.url.path.endswith("/chat/completions")]
    assert "X-Session-ID" not in chat.headers


async def test_cached_prompt_tokens_are_counted_apart(db, clock):
    llm = _llm(db, clock, [provider(FakeGiga(precached=100))])
    await llm.complete("assistant", {"required": []}, "text", system="s", content="a")
    await llm.complete("assistant", {"required": []}, "text", system="s", content="b")
    assert await llm.usage.tokens_between(clock.today(), clock.today()) == {"GigaChat-2-Max": (240, 60)}
    assert await llm.usage.precached_between(clock.today(), clock.today()) == {"GigaChat-2-Max": 200}


async def test_status_shows_the_cached_share(db, clock):
    env = await make_env(db, clock)
    await env.ctx.usage.add_tokens(clock.today(), "GigaChat-3-Ultra", 12000, 3456, precached=8000)
    text = await status_answer(env.ctx)
    assert "GigaChat-3-Ultra: 15 456 (вход 12 000, выход 3 456, кэш 8 000)" in text
    await env.ctx.usage.add_tokens(clock.today(), "GigaChat-2-Max", 1000, 0)
    assert "GigaChat-2-Max: 1 000 (вход 1 000, выход 0)" in await status_answer(env.ctx)


async def test_the_precached_column_comes_to_an_old_table(db):
    from planner.migrations import CORE_MIGRATIONS, columns, migrate

    await db.execute("DELETE FROM schema_migrations WHERE name = '0009_llm_tokens_precached'")
    await db.execute("DROP TABLE llm_tokens")
    await db.execute("CREATE TABLE llm_tokens (day TEXT NOT NULL, model TEXT NOT NULL, task TEXT NOT NULL DEFAULT '',"
                     " prompt INTEGER NOT NULL DEFAULT 0, completion INTEGER NOT NULL DEFAULT 0,"
                     " calls INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, model, task))")
    assert await migrate(db, "core", CORE_MIGRATIONS) == ["0009_llm_tokens_precached"]
    assert "precached" in await columns(db, "llm_tokens")


async def test_the_assistant_prompt_puts_the_fixed_parts_first(db, clock, tmp_path):
    env = await make_env(db, clock, data_dir=str(tmp_path))
    env.ctx.path("about.md").parent.mkdir(parents=True, exist_ok=True)
    env.ctx.path("about.md").write_text("Аня, ИТМО.", encoding="utf-8")
    await env.ctx.kv.set("myitmo_hide", ["чт python лаба"])
    prompt = await assistant.system_prompt(env.ctx, capture_on=True)
    fixed = [prompt.index("Аня, ИТМО."), prompt.index("Вопросы по истории"), prompt.index("Запись в план")]
    changing = [prompt.index("Постоянное расписание"), prompt.index("Уже скрытые пары")]
    assert max(fixed) < min(changing)


def test_an_exhausted_model_is_tried_again_after_a_few_hours():
    t = [1_900_000_000.0]
    giga = GigaChatProvider("KEY", model="GigaChat-3-Ultra", fallback_models=("GigaChat-2-Max",), now=lambda: t[0])
    giga.exhausted.add("GigaChat-3-Ultra")
    req = type("R", (), {"model": None, "task": "parse"})()
    assert giga._models(req) == ["GigaChat-2-Max"]
    t[0] += 4 * 3600
    assert giga._models(req) == ["GigaChat-3-Ultra", "GigaChat-2-Max"]
    assert giga.exhausted == set()
