"""A guest's /export: through the production dispatcher, a zip in his chat with
his base and plan.md — his open items with date and time first, then the done ones; nothing of the owner's."""

import io
import sqlite3
import zipfile
from contextlib import closing
from datetime import datetime, time

from planner.features import load_features
from planner.models import Item, ItemStatus, ItemType
from tests.integration.harness import buttons, news, private
from tests.integration.test_guest_edges import UID, admit, guest_live, say_as
from tests.test_study import FRI, MSK
from tests.test_tenants import MARK


async def test_his_export_is_his_base_and_his_plan_open_first(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await live.ctx.items.insert(Item(type=ItemType.TASK, title=MARK, topic="summary", status=ItemStatus.ACTIVE))
    guest = await admit(live, UID)
    gpt = live.guest_gpt[UID]
    gpt.llm.rules["стоматолог"] = {"date": "2026-10-20", "start_time": "15:00"}
    gpt.llm.rules["отчёт"] = {"type": "deadline", "date": "2026-10-21"}
    gpt.on("assistant", news("стоматолог во вторник в 15", topic="summary"), news("купить молоко", topic="summary"),
           news("отчёт до среды", topic="summary"), news("купить носки", topic="summary"))
    for n, text in enumerate(["стоматолог во вторник в 15", "купить молоко", "отчёт до среды"], start=800):
        await say_as(live, UID, text, msg_id=n)
    mark = live.api.mark()
    await say_as(live, UID, "купить носки", msg_id=803)  # recorded, then «Не то»: dropped, not in his plan
    (receipt,) = live.api.sends(chat=UID, since=mark)
    await live.press(buttons(receipt)[0], under=live.api.msg_id(receipt), chat=private(UID), thread=None, user=UID)
    await guest.items.insert(Item(type=ItemType.TASK, title="купить кабель", topic="summary", status=ItemStatus.DONE,
                                  start_at=datetime.combine(FRI, time(0), tzinfo=MSK), all_day=True))

    mark = live.api.mark()
    await say_as(live, UID, "/export")
    (doc,) = live.api.named("SendDocument", since=mark)
    assert doc.chat_id == UID and doc.document.filename == "planner-export.zip"
    assert all(m.chat_id == UID for m in live.api.sends(since=mark))
    with zipfile.ZipFile(io.BytesIO(doc.document.data)) as archive:
        names = archive.namelist()
        plan = archive.read("plan.md").decode()
        base = tmp_path / "exported.db"
        base.write_bytes(archive.read("planner.db"))
    assert names[:2] == ["planner.db", "plan.md"]
    assert plan == ("# Мой план\n\n"
                    "## Открытое\n\n"
                    "- 20.10.2026 15:00 стоматолог во вторник в 15\n"
                    "- 21.10.2026 отчёт до среды\n"
                    "- купить молоко\n\n"
                    "## Сделано\n\n"
                    "- 16.10.2026 купить кабель\n")
    assert MARK not in plan
    with closing(sqlite3.connect(base)) as con:  # his base itself, a working SQLite file: his items only
        titles = sorted(t for (t,) in con.execute("SELECT title FROM items"))
    assert titles == sorted(["стоматолог во вторник в 15", "купить молоко", "отчёт до среды", "купить носки",
                             "купить кабель"])
    assert gpt.asked().count("assistant") == 4 and live.gpt.asked() == []  # /export itself asks no model
