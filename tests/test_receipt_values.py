"""The receipt shows every value the model read, so that an invented one is seen."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType, Stage
from planner.services import capture
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")


@pytest.fixture
async def env(db, clock, tmp_path):
    return await make_env(db, clock, data_dir=str(tmp_path))


def at(day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=MSK)


@pytest.mark.parametrize("fields, shown", [
    ({"type": ItemType.DEADLINE, "start_at": at(20, 9)}, "до вт 20.10 09:00"),
    ({"type": ItemType.DEADLINE, "start_at": at(20), "all_day": True}, "до вт 20.10"),
    ({"type": ItemType.EVENT, "start_at": at(20, 14), "end_at": at(20, 15, 30)}, "вт 20.10 14:00–15:30"),
    ({"type": ItemType.EVENT, "start_at": at(20, 14), "end_at": at(21, 9)}, "вт 20.10 14:00 – ср 21.10 09:00"),
    ({"type": ItemType.EVENT, "start_at": at(20), "end_at": at(22), "all_day": True}, "вт 20.10 – чт 22.10"),
    ({"type": ItemType.EVENT, "start_at": at(20), "end_at": at(20), "all_day": True}, "вт 20.10"),
    ({"type": ItemType.TASK, "start_at": at(20), "all_day": True, "stage": Stage.UPLOAD}, "вт 20.10 · залить"),
    ({"type": ItemType.TASK, "start_at": at(20), "all_day": True, "stage": Stage.DO}, "вт 20.10"),
])
async def test_the_receipt_shows_the_hour_the_end_and_the_stage(env, fields, shown):
    item = Item(title="отчёт", topic="itmo", status=ItemStatus.ACTIVE, **fields)
    assert capture.line(env.ctx, item) == f"📌 отчёт · {shown} · itmo"


async def test_a_question_about_an_item_stays_short(env):
    item = Item(title="ужин", topic="itmo", status=ItemStatus.ACTIVE, type=ItemType.EVENT, start_at=at(20, 14),
                end_at=at(20, 15), stage=Stage.UPLOAD)
    assert capture.line(env.ctx, item, topic=False) == "ужин · вт 20.10 14:00"
