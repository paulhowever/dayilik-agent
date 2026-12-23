"""The guests' short news (services/announce.py): only a file in planner/announcements, at most three short lines,
each guest once, never the owner, never in the quiet hours, never a stale one."""

from datetime import datetime
from pathlib import Path

import pytest

from planner.services import announce
from planner.services.changes import announce_changes
from planner.tenants import Tenants
from tests.conftest import MSK
from tests.fakes import FakeMessenger, make_env
from tests.test_tenants import UID, tenant_of


SHIPPED = Path(announce.__file__).resolve().parent.parent / "announcements"


@pytest.mark.parametrize("name,text", [
    ("2026-12-11", "• без заголовка\n"),
    ("2026-12-11", "Заголовок\n"),
    ("2026-12-11", "Заголовок\n• 1\n• 2\n• 3\n• 4\n"),
    ("2026-12-11", "Заголовок\n• 1\nпросто строка\n"),
    ("news", "Заголовок\n• 1\n"),
])
def test_a_wrong_shape_is_refused(name, text):
    with pytest.raises(ValueError):
        announce.parse(name, text)


def test_render_escapes_and_bolds_the_title():
    a = announce.parse("2026-12-11-calendar", "Что нового\n• a <b> & c\n")
    assert a.render() == "<b>Что нового</b>\n• a &lt;b&gt; &amp; c"


async def _env(db, clock, tmp_path, monkeypatch):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.tenants = Tenants(e.ctx)
    tg = FakeMessenger(chat_id=UID)
    guest = await tenant_of(e.ctx, tmp_path, tg=tg)
    e.ctx.tenants.add(guest)
    folder = tmp_path / "ann"
    folder.mkdir()
    monkeypatch.setattr(announce, "FOLDER", folder)
    return e, guest, tg, folder


async def test_each_guest_hears_it_once_outside_his_quiet_hours(db, clock, tmp_path, monkeypatch):
    e, guest, tg, folder = await _env(db, clock, tmp_path, monkeypatch)
    try:
        (folder / "2026-10-15.txt").write_text("Что нового\n• стикер\n", encoding="utf-8")
        (folder / "broken.txt").write_text("• нет заголовка\n", encoding="utf-8")
        clock.set(datetime(2026, 10, 16, 5, 0, tzinfo=MSK))  # the quiet hours
        assert await announce.tell_people(e.ctx) == 0
        assert tg.sent == []
        clock.set(datetime(2026, 10, 16, 10, 0, tzinfo=MSK))
        assert await announce.tell_people(e.ctx) == 1
        assert [m.text for m in tg.sent] == ["<b>Что нового</b>\n• стикер"]
        assert await announce.tell_people(e.ctx) == 0  # once
        assert e.tg.sent == []  # the owner has his own deploy line
    finally:
        await guest.db.close()


async def test_a_stale_one_and_an_empty_folder_say_nothing(db, clock, tmp_path, monkeypatch):
    e, guest, tg, folder = await _env(db, clock, tmp_path, monkeypatch)
    try:
        clock.set(datetime(2026, 10, 16, 10, 0, tzinfo=MSK))
        assert await announce.tell_people(e.ctx) == 0
        (folder / "2026-10-01.txt").write_text("Старое\n• давно\n", encoding="utf-8")
        (folder / "2026-10-20.txt").write_text("Будущее\n• ещё не выкатилось\n", encoding="utf-8")
        assert await announce.tell_people(e.ctx) == 0
        assert tg.sent == []
    finally:
        await guest.db.close()


async def test_the_deploy_job_tells_the_guests(db, clock, tmp_path, monkeypatch):
    e, guest, tg, folder = await _env(db, clock, tmp_path, monkeypatch)
    try:
        (folder / "2026-10-16.txt").write_text("Что нового\n• календарь\n", encoding="utf-8")
        clock.set(datetime(2026, 10, 16, 10, 0, tzinfo=MSK))
        await announce_changes(e.ctx)
        assert [m.text for m in tg.sent] == ["<b>Что нового</b>\n• календарь"]
    finally:
        await guest.db.close()


def test_the_folder_is_inside_the_image():
    assert SHIPPED.parent.name == "planner"  # Dockerfile copies planner/, not docs/ (.dockerignore)


async def test_one_sticker_follows_the_news_only_when_his_memes_are_on(db, clock, tmp_path, monkeypatch):
    e, guest, tg, folder = await _env(db, clock, tmp_path, monkeypatch)
    try:
        tg.sticker_sets["hotcherry"] = ["s1", "s2"]
        clock.set(datetime(2026, 10, 16, 10, 0, tzinfo=MSK))
        (folder / "2026-10-15.txt").write_text("Что нового\n• стикер\n", encoding="utf-8")
        await announce.tell_people(e.ctx)
        assert len(tg.sent) == 1 and tg.stickers == []  # memes off: the text alone
        await guest.kv.set("praise_sticker", True)
        (folder / "2026-10-16.txt").write_text("Ещё\n• календарь\n", encoding="utf-8")
        await announce.tell_people(e.ctx)
        assert len(tg.sent) == 2 and len(tg.stickers) == 1
    finally:
        await guest.db.close()


async def test_a_missing_pack_keeps_the_news(db, clock, tmp_path, monkeypatch):
    e, guest, tg, folder = await _env(db, clock, tmp_path, monkeypatch)
    try:
        await guest.kv.set("morning_sticker", True)
        clock.set(datetime(2026, 10, 16, 10, 0, tzinfo=MSK))
        (folder / "2026-10-15.txt").write_text("Что нового\n• стикер\n", encoding="utf-8")
        assert await announce.tell_people(e.ctx) == 1
        assert tg.stickers == [] and len(tg.sent) == 1
        assert await announce.tell_people(e.ctx) == 0  # told once all the same
    finally:
        await guest.db.close()
