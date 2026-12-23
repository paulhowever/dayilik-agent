"""Where a person's data lives: data/users/<id>/ (planner.db, about.md, tokens), one folder per person.

In the older layout the owner's files lived in data/ itself: prepare_owner() moves them once at start, after an online
backup to data/backups/, and checks COUNT(*) of every table before and after; any failure puts everything back and
the bot runs on the old layout (the owner is told). No row is rewritten: the base and the files only change folder.

The owner's vault and vault_out stay in data/: the Mac's rsync keys are pinned to them (rrsync).
An image from before the move would open a fresh empty data/planner.db: deploy/rollback.sh refuses it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from planner.config import Settings

log = logging.getLogger(__name__)

USERS = "users"
DB_NAME = "planner.db"
BACKUP_KEY = "backup.key"  # a person's own key for his backup copies (ensure_backup_key)
# The owner's files that used to sit in data/ next to the base.
OWNER_FILES = ("about.md", "itmo_tokens.json", "course_site_session.json")
TWO_BASES_SEEN = ".two_bases_reported"  # in data/backups/: the old base's mtime the owner was last told about


@dataclass(frozen=True)
class Layout:
    root: Path  # the person's folder: ctx.path(name) is root / name
    db: str  # his planner.db
    vault: Path  # his Obsidian pages (the owner's: data/vault, synced from the Mac)
    vault_out: Path  # his closed days, weeks and months for the vault (the owner's: data/vault_out)


def log_tag(user_id: int | None) -> str:
    """A person in the logs: a short hash of his id, never the id itself."""
    return "u" + hashlib.sha256(str(user_id).encode()).hexdigest()[:8]


def user_dir(data_dir: str | Path, user_id: int) -> Path:
    return Path(data_dir) / USERS / str(user_id)


def legacy_layout(settings: Settings) -> Layout:
    """The single-owner layout: everything in data/ (still used in setup mode and when the move failed)."""
    data = Path(settings.data_dir)
    return Layout(data, settings.db_path, data / "vault", data / "vault_out")


def owner_layout(settings: Settings) -> Layout:
    if settings.owner_id is None:
        return legacy_layout(settings)
    data = Path(settings.data_dir)
    root = user_dir(data, settings.owner_id)
    return Layout(root, str(root / DB_NAME), data / "vault", data / "vault_out")


def person_layout(settings: Settings, user_id: int) -> Layout:
    """Anyone else's folder: everything of his in it, his vault too (he has none in v1)."""
    root = user_dir(settings.data_dir, user_id)
    return Layout(root, str(root / DB_NAME), root / "vault", root / "vault_out")


def ensure_backup_key(root: Path) -> Path:
    """A person's own backup key: 32 random bytes as one hex line, 600, made once and never
    changed. deploy/localbackup.sh seals his copies with it; /forget removes it with his folder, and his old copies
    become unreadable once the 14-day keys set has rotated. The owner has none. An unwritable key is not fatal: the
    backup script makes it that night."""
    path = root / BACKUP_KEY
    if path.exists():
        return path
    root.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # made a moment ago by another start or by the backup
        return path
    with os.fdopen(fd, "w", encoding="ascii") as out:
        out.write(secrets.token_hex(32) + "\n")
    return path


def table_counts(path: str | Path) -> dict[str, int]:
    with closing(sqlite3.connect(path)) as conn:
        names = [n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {n: conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}


def _backup(src: Path, dest_dir: Path, now: datetime) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"planner-premove-{now:%Y-%m-%d-%H%M%S}.db"
    try:
        with closing(sqlite3.connect(src)) as source, closing(sqlite3.connect(dest)) as target:
            source.backup(target)
    except Exception:
        dest.unlink(missing_ok=True)  # never leave a half copy that looks like a backup
        raise
    return dest


def _checkpoint(path: Path) -> None:
    """Fold the -wal into the base file and leave the WAL mode, so the one file holds every row."""
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")


def _move_files(src: Path, dest: Path, moved: list[str]) -> None:
    """Move the owner's files that are not in dest yet; each one moved is appended to `moved` at once, so a failure
    half-way still knows what to put back."""
    for name in OWNER_FILES:
        old, new = src / name, dest / name
        if old.exists() and not new.exists():
            shutil.move(old, new)
            moved.append(name)
        elif old.exists():
            log.warning("%s is both in data/ and in the owner's folder: the one in data/ is left", name)


def _two_bases(old_db: Path, backups: Path) -> str | None:
    """The line about a planner.db in both places, once per state of the old file (not on every restart)."""
    stamp = str(old_db.stat().st_mtime_ns)
    seen = backups / TWO_BASES_SEEN
    if seen.exists() and seen.read_text(encoding="utf-8").strip() == stamp:
        return None
    backups.mkdir(parents=True, exist_ok=True)
    seen.write_text(stamp, encoding="utf-8")
    return ("⚠️ Нашёл две базы: data/planner.db и data/users/…/planner.db. Работаю на второй (она новее), "
            "data/planner.db не трогал — посмотри и удали руками.")


def prepare_owner(settings: Settings, *, now: datetime) -> tuple[Layout, str | None]:
    """Move the owner's data into his folder if it is still in data/: (the layout to run on, a line for the owner
    when something needs his eyes)."""
    if settings.owner_id is None:
        return legacy_layout(settings), None
    target, legacy = owner_layout(settings), legacy_layout(settings)
    old_db, new_db = Path(legacy.db), Path(target.db)
    backups = legacy.root / "backups"
    target.root.mkdir(parents=True, exist_ok=True)
    if not old_db.exists():
        try:
            _move_files(legacy.root, target.root, [])  # a move cut after the base: the files follow now
        except OSError:
            log.exception("moving the owner's files failed: they stay in data/ for now")
        return target, None
    if new_db.exists():
        log.error("planner.db is both in data/ and in the owner's folder: running on the folder's")
        return target, _two_bases(old_db, backups)
    backup: Path | None = None
    moved: list[str] = []
    try:
        before = table_counts(old_db)
        backup = _backup(old_db, backups, now)
        _checkpoint(old_db)
        os.replace(old_db, new_db)
        for suffix in ("-wal", "-shm"):  # empty after the checkpoint; never leave them next to the wrong base
            Path(f"{old_db}{suffix}").unlink(missing_ok=True)
        after = table_counts(new_db)
        if after != before:
            raise RuntimeError(f"row counts differ in {sorted(k for k in before if before[k] != after.get(k))}")
        _move_files(legacy.root, target.root, moved)
    except Exception:
        log.exception("moving the owner's data failed: back to data/")
        if new_db.exists() and not old_db.exists():
            os.replace(new_db, old_db)
        for name in moved:
            shutil.move(target.root / name, legacy.root / name)
        where = f"бэкап до переноса — {backup.name}" if backup else "бэкап не сделан, база не тронута"
        return legacy, f"⚠️ Не получилось перенести базу в data/users/: работаю по-старому, из data/; {where}. " \
                       "Подробности в логах."
    log.info("the owner's data moved to his folder: %d tables, files %s, backup %s", len(after), moved, backup.name)
    return target, None
