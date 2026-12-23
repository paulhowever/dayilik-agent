"""A schedule file from the «Учёба» screen: the raw body of a PNG, JPEG or PDF.
POST /api/study/file — the body is read here, in memory only, after _guard checked the signature, the consent and the
type: over its cap 413, first bytes not its type 415, a file of his still being read 409; then 202 and the reading is
a task of his inflight (the model with its queue takes longer than a request may). GET says reading | ready (the
lines) | failed (the word) | none. POST /api/study/file/apply {"add": bool} resolves the stored offer as «Да / Нет» in
the chat does; {"keep": [row numbers]} adds only the rows left after ✕, [] adds nothing. One reading per person
in his ctx.extras, 15 minutes; a restart forgets it. The file goes to the model through ctx.study_file (the media
feature's: the core never imports it) and nowhere else: no disk, no base, no log of its name or lines — a tag, the
type, the size and the outcome."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import web

from planner.services import chat_actions
from planner.storage import log_tag
from planner.text.ru import with_count
from planner.webapp import server

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

PATH = "/api/study/file"
APPLY_PATH = "/api/study/file/apply"
PDF = "application/pdf"
MAGIC = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n", PDF: b"%PDF"}
TYPES = frozenset(MAGIC)
MB = 1024 * 1024
CAPS = {PDF: 10 * MB}  # a picture 5 MB, as in the chat
IMAGE_CAP = 5 * MB
KEEP_SECONDS = 15 * 60
CHUNK = 64 * 1024
STATE = "webapp.study_file"  # his ctx.extras: his one reading
LIMITS: web.AppKey[server.Limits] = web.AppKey("study_file_limits")
_TAG = re.compile(r"<[^>]+>")


@dataclass
class Reading:
    at: float
    size: int
    task: asyncio.Task[None] | None = None
    found: dict[str, Any] | None = None
    error: str | None = None
    dated: int = 0
    decided: bool = False

    @property
    def reading(self) -> bool:
        return self.found is None and self.error is None


def _current(ctx: AppContext, now: float) -> Reading | None:
    found: Reading | None = ctx.extras.get(STATE)
    if found is not None and not found.reading and now - found.at > KEEP_SECONDS:
        ctx.extras.pop(STATE, None)
        return None
    return found


async def _body(request: web.Request, cap: int) -> bytes | None:
    """The body, or None once it grows past the cap (client_max_size is the JSON routes': not read through here)."""
    data = bytearray()
    async for chunk in request.content.iter_chunked(CHUNK):
        data += chunk
        if len(data) > cap:
            return None
    return bytes(data)


def _refused(ctx: AppContext, kind: str, why: str, status: int, text: str) -> web.Response:
    log.info("webapp: %s study file %s refused:%s", log_tag(ctx.owner.id), kind, why)
    return server._error(status, text)


async def start(request: web.Request) -> web.Response:
    ctx: AppContext = request[server.CTX]
    if ctx.study_file is None:
        return server._error(404, "загрузки файла здесь нет")
    now = request.app[server.NOW]()
    was = _current(ctx, now)
    if was is not None and was.reading:
        return server._error(409, "Уже читаю файл")
    kind = request.content_type
    if kind not in TYPES:
        return _refused(ctx, "other", "type", 415, "нужно фото, PNG, JPEG или PDF")
    cap = CAPS.get(kind, IMAGE_CAP)
    if (request.content_length or 0) > cap:
        return _refused(ctx, kind, "size", 413, "файл больше предела")
    if not request.app[LIMITS].allow(ctx.owner.id or 0, now):
        return _refused(ctx, kind, "often", 429, "слишком часто, подожди немного")
    data = await _body(request, cap)
    if data is None:
        return _refused(ctx, kind, "size", 413, "файл больше предела")
    if not data.startswith(MAGIC[kind]):
        return _refused(ctx, kind, "type", 415, "формат не тот")
    reading = Reading(now, len(data))
    ctx.extras[STATE] = reading
    reading.task = asyncio.create_task(ctx.inflight.run(_read(ctx, reading, data, kind)), name="webapp:study_file")
    return web.json_response({"state": "reading"}, status=202)


async def _read(ctx: AppContext, reading: Reading, data: bytes, kind: str) -> None:
    hook = ctx.study_file
    try:
        got: dict[str, Any] | str = await hook(ctx, data, kind) if hook is not None else "failed"
    except Exception:  # a failure nobody foresaw: the screen says so, the log has its trace (never the file)
        log.exception("webapp: study file reading failed")
        got = "failed"
    del data
    if isinstance(got, str):
        reading.error = got
    elif not got["lines"] and not got["notes"]:
        reading.error, reading.dated = "empty", int(got["dated"])
    else:
        reading.found = got
    log.info("webapp: %s study file %s %d KB %s", log_tag(ctx.owner.id), kind, reading.size // 1024,
             reading.error or "read")


async def state(request: web.Request) -> web.Response:
    ctx: AppContext = request[server.CTX]
    if ctx.study_file is None:
        return server._error(404, "загрузки файла здесь нет")
    reading = _current(ctx, request.app[server.NOW]())
    if reading is None or reading.decided:
        return web.json_response({"state": "none"})
    if reading.reading:
        return web.json_response({"state": "reading"})
    if reading.found is None:
        return web.json_response({"state": "failed", "error": reading.error, "dated": reading.dated})
    found = reading.found
    return web.json_response({"state": "ready", "lines": found["lines"], "notes": found["notes"],
                              "dated": found["dated"], "add": found["action"] is not None})


async def apply(request: web.Request) -> web.Response:
    """«Добавить» / «Не добавлять»: chat_actions.resolve of the stored offer, its one transaction deciding a double
    tap or two tabs. The screen sends only the yes or no: nothing it says reaches the settings."""
    ctx: AppContext = request[server.CTX]
    try:
        body = await request.json()
    except ValueError:
        return server._error(400, "не JSON")
    add = body.get("add") if isinstance(body, dict) else None
    keep = body.get("keep") if isinstance(body, dict) else None
    if not isinstance(add, bool) and not isinstance(keep, list):
        return server._error(400, "нужно add: true или false или keep: номера строк")
    reading = _current(ctx, request.app[server.NOW]())
    action = reading.found["action"] if reading is not None and reading.found is not None else None
    if reading is None or reading.found is None or action is None:
        return server._error(409, "нечего добавлять")
    instead = None
    if isinstance(keep, list):  # the rows left after ✕, by their numbers only
        count = len(reading.found["lines"])
        if (len(set(map(repr, keep))) != len(keep)
                or not all(type(n) is int and 0 <= n < count for n in keep)):
            return server._error(400, "такой строки нет")
        add = bool(keep)
        instead = reading.found["kept"](keep) if add and len(keep) < count else None
    if not isinstance(add, bool):
        return server._error(400, "нужно add: true или false")
    reading.decided = True
    answer = await chat_actions.resolve(ctx, action, add, instead=instead)
    if "уже решено" in answer:
        return server._error(409, "уже решено")
    log.info("webapp: %s study file %s", log_tag(ctx.owner.id), "added" if add else "declined")
    if add:  # the chat holds the history, /undo there must be clear; not in quiet hours
        rows = reading.found["lines"]
        try:  # best effort: the rows are saved already, a failed line must not say «не получилось» on the screen
            await ctx.notifier.send_silent("ping:study_file", receipt([rows[n] for n in keep] if keep else rows))
        except Exception:  # the trace only: never the rows
            log.exception("webapp: %s study file line not sent", log_tag(ctx.owner.id))
    return web.json_response({"done": html.unescape(_TAG.sub("", answer))})


def receipt(rows: list[dict[str, str]]) -> str:
    """«📎 Из файла в «Учёбу»: 2 пары, 1 ссылка, день лаб. /undo — вернуть» — what «Добавить» put, counted."""
    count = Counter(r["kind"] for r in rows)
    said = [with_count(count[kind], *words) for kind, words in _WORDS.items() if count[kind]]
    said += ["день лаб"] if count["lab_day"] else []
    return f"📎 Из файла в «Учёбу»: {', '.join(said)}. /undo — вернуть"


_WORDS = {"class": ("пара", "пары", "пар"), "link": ("ссылка", "ссылки", "ссылок"),
          "hide": ("скрытое слово", "скрытых слова", "скрытых слов")}


def add_routes(app: web.Application) -> None:
    """The three routes, and their own limit: a file in 10 s and 20 an hour per person (the day's tokens are
    the real cap)."""
    app[LIMITS] = server.Limits(gap=10.0, hourly=20)
    app.router.add_post(PATH, start)
    app.router.add_get(PATH, state)
    app.router.add_post(APPLY_PATH, apply)
