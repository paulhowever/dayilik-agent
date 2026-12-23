"""«Что ты умеешь?»: code, no model, answers with the short map of
/help and «Ещё не пробовал» — three of the person's own hint records he has not used yet; /help ends the same way."""

from __future__ import annotations


import pytest

from planner.bot import handlers_core
from planner.features import load_features
from planner.features.media import SCHEDULE_LABEL, MediaFeature
from planner.features.proactive import ProactiveFeature
from planner.services import hints
from tests.fakes import OWNER, live_env, make_env
from tests.test_access import UID, let_in, make_access, say, started, stopped, to
from tests.test_runs_instance import tenant_of

ASKS = ["что ты умеешь?", "Что умеешь", "а что ты можешь?", "как тобой пользоваться?", "что ты умеешь делать?!"]
# a plan line with the word in another sense: a deed, not a question to the bot
NOT_ASKS = ["спросить у Гоши, что ты умеешь делать на созвоне", "что умеешь — то и пиши в анкете до пт",
            "что ты можешь сделать к пятнице по стате"]


@pytest.fixture
async def env(db, clock, tmp_path, monkeypatch):
    async def no_app(_settings, transport=None):
        return None

    monkeypatch.setattr(handlers_core, "current_url", no_app)
    e = await started(await live_env(db, clock, features=[ProactiveFeature(), *load_features(("signup",))],
                                     data_dir=str(tmp_path)))
    await make_access(e, tmp_path)  # the guest packs of prod: media and markets among them
    yield e
    await stopped(e)


@pytest.mark.parametrize("text", ASKS)
def test_the_questions_are_caught(text):
    assert hints.asks_what_i_can(text)


@pytest.mark.parametrize("text", NOT_ASKS)
def test_a_plan_line_with_the_words_is_not(text):
    assert not hints.asks_what_i_can(text)


async def test_a_used_record_and_a_turned_on_feature_are_not_offered(env):
    t = await let_in(env)
    await hints.used(t, hints.CORE[0].key)
    await t.kv.set("markets_on", True)
    assert await hints.not_tried(t) == [SCHEDULE_LABEL]


async def test_a_guest_without_markets_is_never_offered_them(db, clock, tmp_path):
    main = (await make_env(db, clock, data_dir=str(tmp_path))).ctx
    t = await tenant_of(main, tmp_path, features=[MediaFeature()])
    try:
        assert await hints.not_tried(t) == [hints.REMIND_LABEL, SCHEDULE_LABEL]
    finally:
        await t.db.close()


async def test_a_plan_like_line_goes_to_the_chat_as_before(env):
    await let_in(env)
    before = len(to(env, UID))
    await say(env, UID, NOT_ASKS[0])
    assert not any(hints.NOT_TRIED in (m.text or "") for m in to(env, UID)[before:])


async def test_all_tried_means_no_block(env):
    t = await let_in(env)
    for record in t.discover:
        await hints.used(t, record.key)
    assert await hints.not_tried(t) == []
    await say(env, UID, "/help")
    assert hints.NOT_TRIED not in to(env, UID)[-1].text


# --- «/dd важное» in the short map: the owner's, and a guest's whose map has /dd ---

async def test_the_owners_map_says_dd_important(env):
    await say(env, OWNER, "/help")
    assert handlers_core.DD_IMPORTANT in to(env, OWNER)[-1].text.split("\n\n")[0].splitlines()


async def test_a_guest_with_dd_gets_the_line_and_one_without_does_not(env, db, clock, tmp_path):
    await let_in(env)  # the guest packs of prod: study's /dd among his lines
    await say(env, UID, "что ты умеешь?")
    assert handlers_core.DD_IMPORTANT in to(env, UID)[-1].text
    main = (await make_env(db, clock, data_dir=str(tmp_path / "solo"))).ctx
    t = await tenant_of(main, tmp_path, features=[MediaFeature()])
    try:
        assert await handlers_core.dd_important(t) == ""
    finally:
        await t.db.close()
