"""The chat model's prompt and failure texts on two contexts, the owner's and a guest's: what each
one's prompt holds is read from his data and rights, not from «is this the owner». The first risk is the owner's
private data (profile, vault, history tools) in a guest's prompt."""

import pytest

from planner.services import assistant
from tests.fakes import make_env, prod_guest_features
from tests.test_runs_instance import solo_ctx
from tests.test_tenants import MARK, tenant_of

VAULT_PAGE = "Страница-хранилища-77"


async def _pair(db, clock, tmp_path):
    """The owner (about.md, a vault page, a hidden my.itmo class) and a guest with the prod guest features and the
    same hidden-class row in his own base (an old rule): the same data on both sides."""
    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.path("about.md").parent.mkdir(parents=True, exist_ok=True)
    e.ctx.path("about.md").write_text(f"Профиль {MARK}", encoding="utf-8")

    async def titles() -> list[str]:
        return [VAULT_PAGE]

    e.ctx.vault.titles = titles  # type: ignore[method-assign]
    t = await tenant_of(e.ctx, tmp_path, features=prod_guest_features())
    for ctx in (e.ctx, t):
        await ctx.kv.set("myitmo_hide", ["чт python лаба"])
    return e.ctx, t


async def test_a_guest_prompt_has_no_owner_profile_vault_or_history(db, clock, tmp_path):
    owner, guest = await _pair(db, clock, tmp_path)
    try:
        for capture_on in (False, True):
            his = await assistant.system_prompt(guest, capture_on=capture_on)
            assert MARK not in his and VAULT_PAGE not in his and "Вопросы по истории" not in his
            mine = await assistant.system_prompt(owner, capture_on=capture_on)
            assert MARK in mine and VAULT_PAGE in mine and "Вопросы по истории" in mine
    finally:
        await guest.db.close()


SCENARIO = [  # who, in the prompt, not in the prompt
    ("owner", ("О владельце", "Вопросы по истории", "тренировки обычно в", "Уже скрытые пары my.itmo",
               "hide_lessons", "топике «бот»"),
     ("личном чате с ботом",)),
    ("guest", ("личном чате с ботом", "Запись в план"),
     ("О владельце", "Вопросы по истории", "тренировки обычно в", "Уже скрытые пары my.itmo", "hide_lessons",
      "топике «бот»", "котировки, футбол")),
]


@pytest.mark.parametrize(("who", "present", "absent"), SCENARIO, ids=[s[0] for s in SCENARIO])
async def test_one_scenario_on_two_contexts(db, clock, tmp_path, who, present, absent):
    owner, guest = await _pair(db, clock, tmp_path)
    try:
        system = await assistant.system_prompt(owner if who == "owner" else guest, capture_on=True)
        assert [p for p in present if p not in system] == []
        assert [a for a in absent if a in system] == []
    finally:
        await guest.db.close()


OWNER_DOWN_TEXTS = {
    "day": "на сегодня лимит запросов к модели всё, завтра продолжим",
    "month": "лимит модели на этот месяц всё, утро и напоминания приходят",
    "error": "модель сейчас не отвечает, попробуй чуть позже",
}


async def test_model_failure_texts_of_the_owner_and_a_guest_are_as_before(db, clock, tmp_path):
    owner, guest = await _pair(db, clock, tmp_path)
    try:
        for reason, text in OWNER_DOWN_TEXTS.items():
            assert str(assistant._down(owner, reason)) == text
        pools = assistant._down(owner, "pools", exc=assistant.LLMError("no tokens left: ['anthropic']"))
        assert "Anthropic" in pools and "/status" in pools and pools.why == "На счёте Anthropic кончились деньги"
        assert str(assistant._down(guest, "day")) == ("На сегодня лимит модели всё: ответить сейчас не могу, "
                                                      "спроси завтра.")
        for reason in ("day", "month", "error", "pools"):
            said = assistant._down(guest, reason)
            assert "/status" not in said and "Anthropic" not in said and said.startswith(assistant.GUEST_DOWN[reason])
    finally:
        await guest.db.close()


async def test_the_solo_owner_gets_the_private_chat_texts_and_keeps_his_own(db, clock, tmp_path):
    """No PLANNER_CHAT_ID: the owner gets the prompt and texts of a private chat, with his profile,
    history tools, gym and my.itmo rights kept (they are his data and rights, not the forum's)."""
    solo = await solo_ctx(db, clock, tmp_path)
    solo.path("about.md").parent.mkdir(parents=True, exist_ok=True)
    solo.path("about.md").write_text(f"Профиль {MARK}", encoding="utf-8")
    await solo.kv.set("myitmo_hide", ["чт python лаба"])
    system = await assistant.system_prompt(solo, capture_on=True)
    for present in ("личном чате с ботом", MARK, "Вопросы по истории", "тренировки обычно в", "hide_lessons",
                    "Уже скрытые пары my.itmo"):
        assert present in system, present
    assert "топике «бот»" not in system
    assert str(assistant._down(solo, "day")) == OWNER_DOWN_TEXTS["day"]  # he hosts the model: his words


async def test_the_owner_s_settings_do_not_show_history_tools(db, clock, tmp_path):
    """history_tools is the bot's own switch (the owner's seed), not a line of his /settings."""
    from planner.bot.handlers_core import settings_answer
    from planner.services import rights

    owner = (await make_env(db, clock, data_dir=str(tmp_path))).ctx
    assert await owner.kv.get("history_tools") is True
    assert "history_tools" not in await settings_answer(owner, "")
    assert not rights.can_edit(owner, "history_tools") and not rights.can_edit(owner, "history_tools", chat=True)
