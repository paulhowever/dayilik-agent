"""A fact is {text, at, source, from, tags, msg}; old ones (text and at) and the bot's
own (`source: inferred`) live in one list — shown, forgotten, ceilinged and told to the model each its own way."""

import pytest

from planner.features.proactive import vault_out
from planner.services.chat_actions import memory
from planner.services.chat_actions.base import Proposed
from tests.fakes import make_env

OLD = {"text": "зал теперь вт и чт", "at": "2026-11-01"}  # no new fields: his own word
GUESS = {"text": "любит короткие брифы", "at": "2026-11-10", "source": "inferred", "from": "личка", "tags": [],
         "msg": {"chat": 1, "id": 7}}
SAID = {"text": "кофе без сахара", "at": "2026-11-12", "source": "said", "tags": []}


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    await e.ctx.kv.set("memory_facts", [GUESS, OLD, SAID])  # stored out of order on purpose
    return e


async def test_one_list_his_own_words_first(env):
    assert [f["text"] for f in memory.kept(await env.ctx.kv.get("memory_facts"))] == [
        OLD["text"], SAID["text"], GUESS["text"]]
    text = await memory.memory_command(env.ctx, "")
    assert "1. зал теперь вт и чт" in text and "3. любит короткие брифы <i>(вывел сам, 2026-11-10)</i>" in text
    assert "вывел сам" not in text.split("3.")[0]


async def test_forget_by_number_and_text_works_for_both_kinds(env):
    assert await memory.forget(env.ctx, 3, "любит короткие брифы") == "любит короткие брифы"
    assert [f["text"] for f in await env.ctx.kv.get("memory_facts")] == [OLD["text"], SAID["text"]]
    assert await memory.forget(env.ctx, 1, OLD["text"]) == OLD["text"]
    with pytest.raises(memory.ListChanged):
        await memory.forget(env.ctx, 1, "не то")


async def test_inferred_has_its_own_ceiling_and_the_oldest_goes(env):
    said = [{"text": f"его слово {i}", "at": "2026-11-01"} for i in range(memory.MAX_FACTS)]
    guesses = [{"text": f"догадка {i}", "at": "2026-11-02", "source": "inferred"} for i in range(memory.MAX_INFERRED)]
    full = memory.with_fact(said + guesses, {"text": "новая догадка", "at": "2026-11-03", "source": "inferred"})
    texts = [f["text"] for f in full]
    assert len(full) == memory.MAX_FACTS + memory.MAX_INFERRED
    assert "догадка 0" not in texts and texts[-1] == "новая догадка" and "его слово 0" in texts
    full = memory.with_fact(full, {"text": "ещё слово", "at": "2026-11-04", "source": "said"})
    assert "его слово 0" not in [f["text"] for f in full] and "догадка 1" in [f["text"] for f in full]


async def test_remember_writes_the_new_fields_with_tags_by_code(env):
    await env.ctx.kv.set("memory_facts", [OLD])
    await env.ctx.glossary.upsert_many({"стата": "Статистика"}, "seed")
    assert (await memory.remember(env.ctx, Proposed("remember", "по стате сдаю в среду"))).startswith("✅")
    fact = (await env.ctx.kv.get("memory_facts"))[-1]
    assert fact["source"] == "said" and fact["at"] and isinstance(fact["tags"], list)


async def test_prompt_tells_the_bots_own_apart(env):
    text = await memory.facts_text(env.ctx) or ""
    said, _, noticed = text.partition("Бот заметил сам")
    assert said.startswith("Он просил запомнить:") and "зал теперь вт и чт" in said and "короткие брифы" not in said
    assert "может быть неточно" in noticed and "короткие брифы" in noticed
    await env.ctx.kv.set("memory_facts", [GUESS])
    only = await memory.facts_text(env.ctx) or ""
    assert "Он просил запомнить" not in only and "Бот заметил сам" in only


async def test_vault_memory_reads_both_kinds(env, tmp_path):
    await env.ctx.kv.set("vault_out", True)
    await vault_out.export(env.ctx)
    other = (tmp_path / "vault_out" / "memory" / "прочее.md").read_text(encoding="utf-8")
    assert "зал теперь вт и чт" in other and "любит короткие брифы" in other
