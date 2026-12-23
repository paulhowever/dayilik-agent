"""A request in the chat to change an item's title: the action «rename», applied only on «Да»."""

from __future__ import annotations

from planner.models import ItemStatus, ItemType
from planner.services import chat_actions
from tests import test_capture
from tests.test_asks_phase3 import _item
from tests.test_close_flow import _press

env = test_capture.env


def test_the_chat_model_may_propose_renaming_an_item():
    assert "rename" in chat_actions.KINDS
    assert "rename" in chat_actions.prompt_part()
    assert "rename" in chat_actions.prompt_part(own=False)


def test_normalize_needs_the_words_and_the_new_title():
    assert chat_actions.normalize("rename", "турнир -> ") is None
    assert chat_actions.normalize("rename", "турнир") is None
    assert chat_actions.normalize("rename", "без даты: турнир → Участвовать") == chat_actions.Proposed(
        "rename", "1 турнир -> Участвовать")


async def test_rename_without_a_date_after_yes(env):
    item = await _item(env, "Записаться на турнир по шашкам", day=25, type=ItemType.DEADLINE, topic="me")
    other = await _item(env, "Записаться к врачу", day=26, type=ItemType.DEADLINE, topic="me")
    proposed = chat_actions.normalize("rename", "турнир шашкам -> Участвовать в турнире по шашкам")
    prep = await chat_actions.prepare(env.ctx, proposed, "переименуй турнир по шашкам, без дд")
    assert prep.closing.startswith("<b>Переименовать?</b>") and "Участвовать" in prep.closing, prep.closing
    assert "без даты" in prep.closing, prep.closing
    said = await _press(env, prep.proposed.kind, prep.proposed.arg)
    saved = await env.ctx.items.get(item.id)
    assert saved.title == "Участвовать в турнире по шашкам" and saved.start_at is None, said
    assert saved.status == ItemStatus.ACTIVE and (await env.ctx.items.get(other.id)).title == "Записаться к врачу"
    await env.ctx.actions.undo()  # one /undo: the old title and the date back
    back = await env.ctx.items.get(item.id)
    assert back.title == "Записаться на турнир по шашкам" and back.start_at is not None


async def test_rename_keeps_the_date_unless_asked(env):
    item = await _item(env, "Записаться на турнир", day=25, type=ItemType.DEADLINE, topic="me")
    prep = await chat_actions.prepare(env.ctx, chat_actions.normalize("rename", "турнир -> Участвовать"),
                                      "переименуй турнир в Участвовать")
    await _press(env, prep.proposed.kind, prep.proposed.arg)
    saved = await env.ctx.items.get(item.id)
    assert saved.title == "Участвовать" and saved.start_at == item.start_at


async def test_rename_of_no_such_item_says_so(env):
    prep = await chat_actions.prepare(env.ctx, chat_actions.normalize("rename", "турнир -> Участвовать"),
                                      "переименуй турнир")
    assert prep.proposed is None and prep.text.startswith("Не нашёл"), prep


def test_a_date_off_tail_of_the_new_title_is_no_part_of_it():
    assert chat_actions.normalize("rename", "турнир -> Участвовать, без дд") == chat_actions.Proposed(
        "rename", "1 турнир -> Участвовать")
