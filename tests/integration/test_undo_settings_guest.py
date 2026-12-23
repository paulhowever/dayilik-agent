"""/undo of a setting for another person: his /settings, then his /undo, puts his own value and his own job back,
in his base; the owner's settings stay as they were. The owner's /undo of a setting says what it took back.
Through the production dispatcher."""

from planner.features import load_features
from planner.models import Item, ItemStatus, ItemType
from planner.services import ceilings
from tests.fakes import BOT_THREAD
from tests.integration.test_guest_edges import UID, admit, answer, guest_live
from tests.integration.test_scenario_settings import fires


def _settings(kv: dict) -> dict:
    """The owner's settings, without his guests' messages a day (services/ceilings: in the owner's state:)."""
    return {k: v for k, v in kv.items() if k != ceilings.KEY}


async def test_his_undo_takes_back_his_setting_and_his_job(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    owner_kv = _settings(await live.ctx.kv.all())
    assert await answer(live, UID, "/settings morning_time 8:30") == "Утро теперь в 08:30."
    assert fires(live, f"{UID}:proactive.morning") == "cron[hour='8', minute='30']"

    await answer(live, UID, "/undo")
    assert await guest.kv.get("morning_time") == "10:00"
    assert fires(live, f"{UID}:proactive.morning") == "cron[hour='10', minute='0']"
    assert _settings(await live.ctx.kv.all()) == owner_kv


async def _owner_says(live, text: str) -> str:
    mark = live.api.mark()
    await live.say(text, thread=BOT_THREAD)
    return live.api.texts(since=mark)[-1]


async def test_the_owners_undo_of_a_setting_says_so(make_live):
    live = await make_live()
    await _owner_says(live, "/settings morning_time 09:00")
    assert await _owner_says(live, "/undo") == "↩️ Откатил: настройка «Утренний план»"
    assert await live.ctx.kv.get("morning_time") == "10:00"
    assert await _owner_says(live, "/undo") == "Нечего откатывать."


async def test_a_deed_then_a_setting_two_undos_take_back_both_in_turn(make_live):
    live = await make_live()
    item = await live.ctx.items.insert(Item(type=ItemType.TASK, title="купить молоко", topic="me",
                                            status=ItemStatus.ACTIVE, all_day=True))
    await live.ctx.actions.done(item.id)
    await _owner_says(live, "/settings morning_time 09:00")
    assert await _owner_says(live, "/undo") == "↩️ Откатил: настройка «Утренний план»"
    assert (await live.ctx.items.get(item.id)).status == ItemStatus.DONE
    assert await _owner_says(live, "/undo") == "↩️ Откатил: «купить молоко»"
    assert (await live.ctx.items.get(item.id)).status == ItemStatus.ACTIVE
    assert await live.ctx.kv.get("morning_time") == "10:00"
