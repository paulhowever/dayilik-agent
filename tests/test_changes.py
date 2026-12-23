# ruff: noqa: ASYNC240 - a tiny local file, as the bot reads it
"""The night's deploy line (services/changes.py): one silent message in «бот» outside the quiet hours, then the
file is gone; in the quiet hours it waits."""

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from planner.services.changes import announce_changes, pending_path, render
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")


def test_the_line_lists_the_owner_phrases_and_counts_the_rest():
    text = render("version 2026.11.08-1\n- доска сама повторяет <правку>\ntech 1\nversion 2026.11.08-2\ntech 2\n")
    assert text == ("Обновился. Что поменялось:\n• доска сама повторяет &lt;правку&gt;\n"
                    "И ещё 3 технические правки — их не видно.\n<i>Версия 2026.11.08-2.</i>")
    assert render("version 1\ntech 2\n").startswith("Обновился: только внутренние правки")
    assert render("") is None


async def test_sent_once_outside_the_quiet_hours_and_waits_inside_them(db, clock, tmp_path):
    env = await make_env(db, clock, data_dir=str(tmp_path))
    path: Path = pending_path(env.ctx)
    path.write_text("version v1\n- новое\ntech 0\n", encoding="utf-8")
    clock.set(datetime(2026, 10, 16, 5, 0, tzinfo=MSK))  # 05:00, the quiet hours
    assert not await announce_changes(env.ctx)
    assert path.exists() and env.tg.sent == []
    clock.set(datetime(2026, 10, 16, 9, 0, tzinfo=MSK))
    assert await announce_changes(env.ctx)
    assert not path.exists()
    assert [m.text for m in env.tg.sent] == ["Обновился. Что поменялось:\n• новое\n<i>Версия v1.</i>"]
    assert not await announce_changes(env.ctx)


async def test_a_restart_after_the_send_does_not_tell_it_twice(db, clock, tmp_path, monkeypatch):
    """The line went out, the file could not be removed, then the process restarted: the same line stays untold."""
    env = await make_env(db, clock, data_dir=str(tmp_path))
    path: Path = pending_path(env.ctx)
    path.write_text("version v1\n- новое\n", encoding="utf-8")
    clock.set(datetime(2026, 10, 16, 9, 0, tzinfo=MSK))
    real_unlink = Path.unlink

    def broken(self, *a, **kw):
        raise OSError("disk")

    monkeypatch.setattr(Path, "unlink", broken)
    await announce_changes(env.ctx)
    monkeypatch.setattr(Path, "unlink", real_unlink)
    monkeypatch.setattr("planner.services.changes._told", {}, raising=False)  # the restart: nothing in memory
    await announce_changes(env.ctx)
    assert len(env.tg.sent) == 1
    assert not list(tmp_path.glob(".changes_*"))
