"""chat_actions keeps its kinds in tables: every kind the model may name (and class_link, which «remember» becomes)
has its «Да» and its preparation, so a new kind can't be added to one and forgotten in the other."""

from __future__ import annotations

import pytest

from planner.services import chat_actions

ALL_KINDS = (*chat_actions.KINDS, "class_link", "same", "abbrev", "subjects_fix", "bundle", "add_classes",
             "importance")


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_every_kind_is_in_both_tables(kind: str) -> None:
    assert kind in chat_actions.APPLY
    assert kind in chat_actions.PREPARE


def test_the_tables_hold_no_other_kind() -> None:
    assert set(chat_actions.APPLY) == set(ALL_KINDS) == set(chat_actions.PREPARE)


def test_prepare_runs_in_the_order_reply_did() -> None:
    assert list(chat_actions.PREPARE)[:5] == ["hide_lessons", "remember", "done", "skip", "move"]


async def test_prepare_without_a_proposal_is_empty() -> None:
    got = await chat_actions.prepare(None, None, "привет")  # type: ignore[arg-type]
    assert got == chat_actions.Prepared()


@pytest.mark.parametrize("p", [chat_actions.Proposed("setting", "praise false"),
                               chat_actions.Proposed("class_link", "https://x.example Матан")])
async def test_a_setting_and_a_class_link_are_proposed_as_they_are(p: chat_actions.Proposed) -> None:
    got = await chat_actions.prepare(None, p, "так и сделай")  # type: ignore[arg-type]
    assert got == chat_actions.Prepared(proposed=p)
