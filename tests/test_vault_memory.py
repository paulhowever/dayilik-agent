"""The «запомни» facts as markdown in data/vault_out/memory, linked to months and
subjects, so the vault's graph draws facts, subjects and months as nodes."""

import pytest

from planner.features.proactive import vault_out
from tests.fakes import make_env


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.mem = tmp_path / "vault_out" / "memory"
    await e.ctx.kv.set("vault_out", True)
    await e.ctx.glossary.upsert_many({"стата": "Статистика"}, "seed")
    await e.ctx.kv.set("memory_facts", [
        {"text": "по стате сдаю в среду", "at": "2026-10-03"},
        {"text": "не ем орехи", "at": "2026-11-05"},
        {"text": "тег вместо at", "at": "", "tags": ["x"]},
    ])
    return e


async def test_files_per_theme_with_links(env):
    written = await vault_out.export(env.ctx)
    assert {"memory/Статистика.md", "memory/прочее.md", "memory/index.md"} <= set(written)
    stat = (env.mem / "Статистика.md").read_text(encoding="utf-8")
    assert "по стате сдаю в среду [[2026-10]] [[Статистика]]" in stat
    other = (env.mem / "прочее.md").read_text(encoding="utf-8")
    assert "не ем орехи [[2026-11]]" in other and "[[Статистика]]" not in other
    index = (env.mem / "index.md").read_text(encoding="utf-8")
    assert all(link in index for link in ("[[Статистика]]", "[[прочее]]", "[[2026-10]]", "[[2026-11]]"))


async def test_unchanged_is_not_rewritten(env):
    await vault_out.export(env.ctx)
    before = (env.mem / "index.md").read_text(encoding="utf-8")
    again = await vault_out.export(env.ctx)
    assert not [p for p in again if p.startswith("memory/")]
    assert (env.mem / "index.md").read_text(encoding="utf-8") == before


async def test_flag_off_writes_nothing(env):
    await env.ctx.kv.set("vault_out", False)
    assert await vault_out.export(env.ctx) == []
    assert not env.mem.exists()


def body(env, name):
    return (env.mem / name).read_text(encoding="utf-8").split("\n---\n", 1)[-1]


async def test_forgotten_facts_blank_their_files(env):
    await vault_out.export(env.ctx)
    await env.ctx.kv.set("memory_facts", [])
    written = await vault_out.export(env.ctx)
    assert {"memory/Статистика.md", "memory/прочее.md", "memory/index.md"} <= set(written)
    assert all(body(env, n) == "" for n in ("Статистика.md", "прочее.md", "index.md"))
    assert not [p for p in await vault_out.export(env.ctx) if p.startswith("memory/")]


async def test_moved_fact_blanks_the_old_theme(env):
    await vault_out.export(env.ctx)
    await env.ctx.kv.set("memory_facts", [{"text": "не ем орехи", "at": "2026-11-05"}])
    await vault_out.export(env.ctx)
    assert body(env, "Статистика.md") == "" and "орехи" in body(env, "прочее.md")


async def test_short_subject_name_needs_a_word_end(env):
    await env.ctx.glossary.upsert_many({"бд": "Базы данных"}, "seed")
    await env.ctx.kv.set("memory_facts", [{"text": "люблю вкусный кофе", "at": "2026-11-05"},
                                          {"text": "сдать бд в пятницу", "at": "2026-11-05"}])
    await vault_out.export(env.ctx)
    assert "кофе" in body(env, "прочее.md") and "бд в пятницу" in body(env, "Базы данных.md")


async def test_what_the_bot_noticed_itself_is_marked(env):
    await env.ctx.kv.set("memory_facts", [{"text": "ложится поздно", "at": "2026-11-05", "source": "inferred"},
                                          {"text": "чай без сахара", "at": "2026-11-05", "source": "said"}])
    await vault_out.export(env.ctx)
    other = (env.mem / "прочее.md").read_text(encoding="utf-8")
    assert "- ложится поздно (вывел сам) [[2026-11]]" in other and "- чай без сахара [[2026-11]]" in other
