"""The owner's Obsidian pages on the server (data/vault, sent from his Mac): an FTS5 index
re-read by mtime and the search the vault tool runs (services/history.py).

Only the white list ever reaches data/vault: the Mac's script drops people, sources and private pages before
rsync. The files are the truth; the index follows them (a page removed on the Mac leaves the index too).
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path

from planner.db import Database
from planner.repo.search import _WORD_RE, fts_query

log = logging.getLogger(__name__)

MAX_PAGES = 3
MAX_CHARS = 4000  # all found pages together, ≈ 1,1 thousand tokens
SYNCED = ".synced"  # written by the Mac on every run: when the vault last came, even with no page changed
_ALIASES_RE = re.compile(r"^aliases:\s*\[(.*)\]\s*$", re.M)
_UPDATED_RE = re.compile(r"^updated:\s*(\S+)", re.M)
_TERM_RE = re.compile(r"[0-9a-zа-яё]+", re.I)
MIN_NAME = 4  # a shorter title (Go, uv) is a hit only as the whole query: as a word of a question it is noise


@dataclass(frozen=True)
class Page:
    path: str
    title: str
    kind: str
    updated: str
    text: str  # the gist (the first paragraph) and the lines around the match, within the budget
    gist: str = ""  # the first paragraph alone, for the answer without the model


def parse(text: str, stem: str) -> tuple[str, list[str], str, str]:
    """(title, aliases, updated, body) of a page; the title is its first «# » heading or the file name."""
    meta, body = "", text
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            meta, body = text[4:end], text[end + 4:].lstrip("-").lstrip("\n")
    found = _ALIASES_RE.search(meta)
    aliases = [a.strip().strip("\"'") for a in found.group(1).split(",") if a.strip()] if found else []
    updated = _UPDATED_RE.search(meta)
    title = stem
    lines = body.splitlines()
    for n, line in enumerate(lines):
        if line.startswith("# "):
            title = line[2:].strip() or stem
            del lines[n]
            break
        if line.strip():
            break
    return title, aliases, updated.group(1) if updated else "", "\n".join(lines).strip()


def prefixed(query: str) -> str:
    """The query with every plain word turned into a prefix (the model writes «лабы матан», the page says
    «в лабах по матану»): a word of 4+ letters loses its last two, at least 3 stay."""
    def one(m: re.Match[str]) -> str:
        w = m.group(0)
        if w.endswith("*") or w.upper() in ("AND", "OR", "NOT"):
            return w
        return (w[:max(3, len(w) - 2)] if len(w) > 3 else w) + "*"

    return _WORD_RE.sub(one, query)


def _gist(body: str) -> list[str]:
    para: list[str] = []
    for line in body.splitlines():
        if line.startswith("#") or not line.strip():
            if para:
                break
            continue
        para.append(line.strip())
    return para


def excerpt(body: str, query: str, budget: int) -> str:
    """The gist, then the lines with the query's words (each under its «##» heading), cut to the budget."""
    gist = _gist(body)
    terms = [t.lower() for t in _TERM_RE.findall(query) if t.upper() not in ("AND", "OR", "NOT")]
    heading = ""
    hits: list[str] = []
    for line in body.splitlines():
        text = line.strip()
        if not text or text in gist:
            continue
        if text.startswith("#"):
            heading = text
            continue
        if any(t in text.lower() for t in terms):
            if heading and heading not in hits:
                hits.append(heading)
            hits.append(text)
    if not hits:  # found by its title or an alias: the start of the page
        hits = [ln.strip() for ln in body.splitlines() if ln.strip() and ln.strip() not in gist]
    text = "\n".join([*gist, *hits])
    if len(text) > budget:
        cut = text[:budget - 1]
        text = (cut.rsplit("\n", 1)[0] if "\n" in cut else cut) + "…"
    return text


class VaultIndex:
    def __init__(self, db: Database, root: Path, tz: tzinfo) -> None:
        self.db = db
        self.root = root
        self.tz = tz

    def _files(self) -> dict[str, Path]:
        if not self.root.is_dir():
            return {}
        found = {}
        for path in self.root.rglob("*.md"):
            rel = path.relative_to(self.root)
            if path.is_file() and not any(part.startswith(".") for part in rel.parts):
                found[rel.as_posix()] = path
        return found

    async def reindex(self) -> tuple[int, int]:
        """Re-read the pages whose mtime changed and drop the removed ones. Returns (changed, removed)."""
        known = {str(r["path"]): float(r["mtime"]) for r in await self.db.fetchall(
            "SELECT path, mtime FROM vault_pages")}
        files = self._files()
        changed = removed = 0
        async with self.db.transaction():
            for rel, path in sorted(files.items()):
                try:
                    mtime = path.stat().st_mtime
                    if known.get(rel) == mtime:
                        continue
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    log.warning("vault page %s not read: %s", rel, type(exc).__name__)
                    continue
                title, aliases, updated, body = parse(text, path.stem)
                kind = rel.split("/", 1)[0] if "/" in rel else ""
                await self.db.execute("DELETE FROM vault_pages WHERE path = ?", (rel,))
                await self.db.execute(
                    "INSERT INTO vault_pages (title, aliases, body, path, kind, updated, mtime)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)", (title, "\n".join(aliases), body, rel, kind, updated, mtime))
                changed += 1
            for rel in known.keys() - files.keys():
                await self.db.execute("DELETE FROM vault_pages WHERE path = ?", (rel,))
                removed += 1
        if changed or removed:
            log.info("vault reindexed: %d changed, %d removed", changed, removed)
        return changed, removed

    async def titles(self) -> list[str]:
        rows = await self.db.fetchall("SELECT title FROM vault_pages")
        return sorted({str(r["title"]) for r in rows}, key=str.casefold)

    async def count(self) -> int:
        return int(await self.db.fetchval("SELECT COUNT(*) FROM vault_pages") or 0)

    def synced_at(self) -> datetime | None:
        """When the Mac last sent the vault: the time it wrote in .synced, else the file's mtime."""
        path = self.root / SYNCED
        try:
            raw = path.read_text(encoding="utf-8").strip()
            mtime = path.stat().st_mtime
        except (OSError, UnicodeDecodeError):
            pages = [p.stat().st_mtime for p in self._files().values()]  # pages without the mark: the newest one
            return datetime.fromtimestamp(max(pages), self.tz) if pages else None
        try:
            when = datetime.fromisoformat(raw)
        except ValueError:
            return datetime.fromtimestamp(mtime, self.tz)
        return when if when.tzinfo else when.replace(tzinfo=self.tz)

    async def _by_name(self, query: str, question: str) -> list[int]:
        """Pages whose title or alias is the whole query, or (MIN_NAME+ letters) a whole-word part of the query or
        the question; the longest name first."""
        whole = " ".join(query.lower().split())
        low = f"{question} {query}".lower()
        hits: list[tuple[int, int]] = []
        for r in await self.db.fetchall("SELECT rowid, title, aliases FROM vault_pages"):
            names = [n.lower() for n in [str(r["title"]), *str(r["aliases"] or "").split("\n")] if n]
            best = max((len(n) for n in names if n == whole or (
                len(n) >= MIN_NAME and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", low))), default=0)
            if best:
                hits.append((best, int(r["rowid"])))
        return [rowid for _, rowid in sorted(hits, reverse=True)]

    async def _by_words(self, query: str) -> list[int]:
        for any_word in (False, True):
            expr = fts_query(query, any_word=any_word)
            if not expr:
                return []
            try:
                rows = await self.db.fetchall(
                    "SELECT rowid FROM vault_pages WHERE vault_pages MATCH ?"
                    " ORDER BY bm25(vault_pages, 10.0, 5.0, 1.0) LIMIT ?", (expr, MAX_PAGES))
            except sqlite3.OperationalError as exc:  # a query FTS5 still refuses: nothing found, not a crash
                log.warning("vault query refused: %s", exc)
                return []
            if rows:
                return [int(r["rowid"]) for r in rows]
        return []

    async def find(self, query: str, *, question: str = "") -> list[Page]:
        """Up to MAX_PAGES pages: the ones named by title or alias first, then the FTS matches; MAX_CHARS in all."""
        words = prefixed(query)
        ids = list(dict.fromkeys([*await self._by_name(query, question), *await self._by_words(words)]))
        ids = ids[:MAX_PAGES]
        if not ids:
            return []
        budget = MAX_CHARS // len(ids)
        pages = []
        for rowid in ids:
            r = await self.db.fetchone("SELECT path, title, kind, updated, body FROM vault_pages WHERE rowid = ?",
                                       (rowid,))
            if r is not None:
                body = str(r["body"])
                pages.append(Page(str(r["path"]), str(r["title"]), str(r["kind"]), str(r["updated"] or ""),
                                  excerpt(body, words, budget), " ".join(_gist(body))))
        return pages
