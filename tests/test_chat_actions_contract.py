"""The contract of «Да» (chat_actions.APPLY): a reply that claims a change («✅ перенёс», «убрал», «запомнил») comes
with a real change in the base — an item, the journal or a setting; when there is nothing to change, the reply says
so («уже …») and nothing changes. E.g. «✅ перенёс» on an item already on that day would claim a change and leave
no journal row."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from datetime import timedelta

import pytest

from planner.models import Item, ItemStatus, ItemType
from planner.services import chat_actions, share
from planner.services.chat_actions import subjects_fix
from tests import test_capture
from tests.test_asks_phase3 import _item

env = test_capture.env

CLAIM_RE = re.compile(r"✅|перен[её]с|убрал|снял|закрыл|отменил|запомнил|скрываю|стадия|готово", re.I)


async def _snapshot(env) -> tuple:
    db = env.ctx.db
    journal = (await db.fetchone("SELECT COUNT(*) AS n FROM journal"))["n"]
    items = [tuple(r) for r in await db.fetchall("SELECT id, type, title, topic, status, start_at, end_at, all_day,"
                                                 " meta FROM items ORDER BY id")]
    settings = [tuple(r) for r in await db.fetchall("SELECT key, value FROM settings WHERE key NOT LIKE 'state:%'"
                                                    " ORDER BY key")]
    glossary = [tuple(r) for r in await db.fetchall("SELECT short, full, source FROM glossary ORDER BY short")]
    return journal, items, settings, glossary


async def _press(env, kind: str, arg: str) -> str:
    action_id = await env.ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, '')",
                                         (kind, arg))
    return await chat_actions.resolve(env.ctx, action_id, True)


async def _klk(env, day=20):
    return await _item(env, "клк по вч гему", day=day, type=ItemType.EVENT, topic="itmo")


async def _move_same_day(env):
    return "move", f"- 0 2026-10-20 {(await _klk(env)).id}"


async def _move_same_topic(env):
    return "move", f"itmo 0 - {(await _klk(env)).id}"


async def _move_undated_again(env):
    return "move", f"- 1 - {(await _klk(env, day=None)).id}"


async def _move_old_row_same_topic(env):
    return "move", f"itmo 0 {(await _klk(env)).id}"  # a button made before the argument carried a day


async def _done_closed(env):
    item = await _klk(env)
    await env.ctx.items.update(item.copy(status=ItemStatus.DONE))
    return "done", str(item.id)


async def _drop_dropped(env):
    item = await _klk(env)
    await env.ctx.items.update(item.copy(status=ItemStatus.DROPPED))
    return "drop", str(item.id)


async def _rename_same(env):
    return "rename", f"0 {(await _klk(env)).id} клк по вч гему"


async def _level_same(env):
    item = await _klk(env)
    await env.ctx.items.update(item.copy(meta={**item.meta, "importance": "high"}))
    return "importance", f"high {item.id}"


async def _level_open(env):
    return "importance", f"high {(await _klk(env)).id}"


async def _same_new_closed(env):
    old = await _klk(env, day=30)
    new = await _item(env, "коллок", day=30, type=ItemType.DEADLINE, topic="itmo")
    await env.ctx.items.update(new.copy(status=ItemStatus.DONE))
    return "same", f"{old.id} {new.id}"


async def _skip_closed(env):
    item = await _item(env, "тренировка", day=16, rrule="FREQ=WEEKLY", routine=True)
    await env.ctx.items.update(item.copy(status=ItemStatus.DONE))
    return "skip", f"{item.id} 2026-10-23 -"


async def _hide_again(env):
    await env.ctx.kv.set("myitmo_hide", ["чт python лаба"])
    return "hide_lessons", "чт python лаба"


async def _link_again(env):
    await env.ctx.kv.set("class_links", {"Матан": "https://x.example/m"})
    return "class_link", "https://x.example/m Матан"


async def _remember_again(env):
    await env.ctx.kv.set("memory_facts", [{"text": "зал вт и чт", "at": "2026-10-15"}])
    return "remember", "зал вт и чт"


async def _abbrev_again(env):
    await env.ctx.glossary.upsert_many({"яз": "Общее языкознание"}, "his")
    return "abbrev", "яз\tОбщее языкознание"


async def _subjects_fixed(env):  # his subjects' items carry his names already
    await _item(env, "стату деф", topic="itmo")
    return "subjects_fix", ""


async def _setting_again(env):
    await env.ctx.kv.set("ask_mood", False)
    return "setting", "ask_mood false"


async def _bundle_new(env):
    await env.ctx.kv.set("class_links", {"Матан": "https://x.example/m"})
    return "bundle", chat_actions.bundle([chat_actions.Proposed("class_link", "https://x.example/m Матан"),
                                          chat_actions.Proposed("class_link", "https://x.example/s Стата")]).arg


async def _bundle_again(env):
    await env.ctx.kv.set("class_links", {"Матан": "https://x.example/m"})
    return "bundle", chat_actions.bundle([chat_actions.Proposed("class_link", "https://x.example/m Матан")]).arg


_CHINESE = {"key": "file-1", "title": "Китайский", "day": "sat", "start": "10:00", "end": "11:30", "every": "week"}


async def _classes_new(env):
    return "add_classes", json.dumps([_CHINESE], ensure_ascii=False)


async def _classes_again(env):
    await env.ctx.kv.set("classes", [{**_CHINESE, "key": "mine"}])
    return "add_classes", json.dumps([_CHINESE], ensure_ascii=False)


async def _shared_again(env):
    env.ctx.settings.group_chat_id = -1009990001
    item = await _klk(env)
    await share.share(env.ctx, [item], share.GROUPMATES)
    return "share", str(item.id)


async def _share_closed(env):
    env.ctx.settings.group_chat_id = -1009990001
    item = await _klk(env)
    await env.ctx.items.update(item.copy(status=ItemStatus.DONE))
    return "share", str(item.id)


NOOPS: dict[str, Callable[..., Awaitable[tuple[str, str]]]] = {
    "move: the same day": _move_same_day, "move: the same topic": _move_same_topic,
    "move: undated again": _move_undated_again, "move: an old row, the same topic": _move_old_row_same_topic,
    "done: closed": _done_closed, "drop: dropped": _drop_dropped, "rename: the same": _rename_same,
    "importance: the same": _level_same,
    "same: the new one closed": _same_new_closed,
    "skip: closed": _skip_closed, "hide_lessons: hidden": _hide_again, "class_link: the same": _link_again,
    "remember: known": _remember_again, "setting: the same value": _setting_again, "abbrev: known": _abbrev_again,
    "subjects_fix: nothing to fix": _subjects_fixed, "bundle: all set": _bundle_again,
    "add_classes: known": _classes_again, "share: theirs already": _shared_again, "share: closed": _share_closed,
}


@pytest.mark.parametrize("case", list(NOOPS))
async def test_nothing_to_change_says_so_and_changes_nothing(env, case):
    kind, arg = await NOOPS[case](env)
    before = await _snapshot(env)
    reply = await _press(env, kind, arg)
    assert not CLAIM_RE.search(reply), reply
    assert await _snapshot(env) == before


async def _move_day(env):
    return "move", f"- 0 2026-10-27 {(await _klk(env)).id}"


async def _move_topic(env):
    return "move", f"summary 0 - {(await _klk(env)).id}"


async def _done_open(env):
    return "done", str((await _klk(env)).id)


async def _drop_open(env):
    return "drop", str((await _klk(env)).id)


async def _rename_open(env):
    return "rename", f"1 {(await _klk(env)).id} коллок по вч гему"


async def _same_open(env):
    old = await _klk(env)
    new = await _item(env, "коллок", day=30, type=ItemType.DEADLINE, topic="itmo")
    return "same", f"{old.id} {new.id}"


async def _skip_open(env):
    item = await _item(env, "тренировка", day=16, rrule="FREQ=WEEKLY", routine=True)
    return "skip", f"{item.id} 2026-10-23 -"


async def _hide_new(env):
    return "hide_lessons", "чт python лаба"


async def _link_new(env):
    return "class_link", "https://x.example/m Матан"


async def _remember_new(env):
    return "remember", "зал вт и чт"


async def _abbrev_new(env):
    return "abbrev", "гл\tОбщее языкознание"


async def _subjects_to_fix(env):
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="Математическая статистика (практика)",
                                    topic="itmo", status=ItemStatus.ACTIVE, start_at=env.ctx.clock.now() + timedelta(1),
                                    meta={"source": "myitmo:1:x"}))
    item = await _item(env, "стату деф", topic="itmo")
    await env.ctx.db.execute("UPDATE items SET subject = 'стата' WHERE id = ?", (item.id,))
    _, proposed = await subjects_fix.report(env.ctx)
    assert proposed is not None
    return proposed.kind, proposed.arg


async def _setting_new(env):
    await env.ctx.kv.set("ask_mood", True)
    return "setting", "ask_mood false"


async def _share_new(env):
    env.ctx.settings.group_chat_id = -1009990001
    return "share", str((await _klk(env)).id)


CHANGES: dict[str, Callable[..., Awaitable[tuple[str, str]]]] = {
    "move: a day": _move_day, "move: a topic": _move_topic, "done": _done_open, "drop": _drop_open,
    "rename": _rename_open, "same": _same_open, "skip": _skip_open, "hide_lessons": _hide_new,
    "class_link": _link_new, "remember": _remember_new, "setting": _setting_new, "abbrev": _abbrev_new,
    "subjects_fix": _subjects_to_fix, "bundle": _bundle_new, "add_classes": _classes_new,
    "share": _share_new, "importance": _level_open,
}


@pytest.mark.parametrize("case", list(CHANGES))
async def test_a_claimed_change_is_in_the_base(env, case):
    kind, arg = await CHANGES[case](env)
    before = await _snapshot(env)
    reply = await _press(env, kind, arg)
    assert CLAIM_RE.search(reply), reply
    assert await _snapshot(env) != before


def test_every_kind_has_both_cases():
    for cases in (NOOPS, CHANGES):
        assert {k.split(":")[0] for k in cases} == set(chat_actions.APPLY)


@pytest.mark.parametrize(("said", "fact"), [
    ("запомни что меня зовут лёва", "меня зовут лёва"),
    ("запомни: читаю по вечерам", "читаю по вечерам"),
])
def test_a_message_that_starts_with_zapomni_is_a_remember_the_model_missed(said, fact):
    assert chat_actions.remember_asked(said) == chat_actions.Proposed("remember", fact)


@pytest.mark.parametrize("said", ["что запомнить на завтра", "запомни", "запомнил бы я это"])
def test_other_messages_are_no_remember(said):
    assert chat_actions.remember_asked(said) is None
