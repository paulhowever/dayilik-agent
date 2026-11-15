
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from planner.storage import log_tag
from planner.webapp import schema
from planner.webapp.auth import AuthError, verify_init_data

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
STATE = "webapp"  # main.extras: (runner, the loop watch)
INTRO = "state:webapp_intro"
REOPEN = "Открой заново из меню бота"
CSP = "default-src 'self'; script-src 'self' https://telegram.org"
SECURITY = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
MAIN: web.AppKey[Any] = web.AppKey("main")
NOW: web.AppKey[Callable[[], float]] = web.AppKey("now")
CTX: web.RequestKey[Any] = web.RequestKey("ctx")  # request: the asker's context

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def _error(status: int, text: str) -> web.Response:
    return web.json_response({"error": text}, status=status)


def _consented(main: AppContext, ctx: AppContext) -> bool:
    """The owner always; another person only while let in and agreed, as bot/middleware lets him in."""
    if ctx is main:
        return True
    uid = ctx.owner.id
    row = ctx.access.users.get(uid) if ctx.access is not None and uid is not None else None
    return row is not None and row.active and row.revoked_at is None


@web.middleware
async def _guard(request: web.Request, handler: Handler) -> web.StreamResponse:
    if request.method == "POST" and request.content_type != "application/json":
        return _error(415, "application/json only")
    if not request.path.startswith("/api/"):
        return await handler(request)
    main = request.app[MAIN]
    scheme, _, init_data = request.headers.get("Authorization", "").partition(" ")
    try:
        if scheme != "tma":
            raise AuthError("no tma header")
        uid = verify_init_data(init_data.strip(), main.settings.bot_token, now=request.app[NOW]())
    except AuthError as exc:
        log.info("webapp: refused (%s)", exc)
        return _error(401, REOPEN)
    ctx = main.tenants.person(uid) if main.tenants is not None else (main if main.owner.is_owner(uid) else None)
    if ctx is None or not _consented(main, ctx):
        log.info("webapp: %s is nobody here", log_tag(uid))
        return _error(403, "нет доступа")
    request[CTX] = ctx
    return await ctx.inflight.run(handler(request))


async def _headers(request: web.Request, response: web.StreamResponse) -> None:
    response.headers.update(SECURITY)
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"


async def _me(request: web.Request) -> web.Response:
    ctx = request[CTX]
    owner = ctx is request.app[MAIN]
    if owner:
        name = str(await ctx.kv.get("owner_name") or "").strip() or "владелец"
    else:
        name = ctx.access.users[ctx.owner.id].name
    screens = ["time", "access", "all"] if owner else ["time", "access"]
    return web.json_response({"owner": owner, "name": name, "screens": screens,
                              "intro": not await ctx.kv.get(INTRO)})


async def _schema(request: web.Request) -> web.Response:
    return web.json_response({"fields": schema.fields_of(request[CTX])})


async def _settings(request: web.Request) -> web.Response:
    return web.json_response({"values": await schema.values_of(request[CTX])})


async def _index(_: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "index.html")


def build_app(main: AppContext, *, now: Callable[[], float] = time.time) -> web.Application:
    app = web.Application(middlewares=[_guard], client_max_size=64 * 1024)
    app[MAIN] = main
    app[NOW] = now
    app.on_response_prepare.append(_headers)
    app.router.add_get("/", _index)
    app.router.add_static("/static/", STATIC)
    app.router.add_get("/api/me", _me)
    app.router.add_get("/api/schema", _schema)
    app.router.add_get("/api/settings", _settings)
    return app


async def watch_loop(interval: float = 1.0, threshold: float = 0.5) -> None:
    loop = asyncio.get_running_loop()
    while True:
        start = loop.time()
        await asyncio.sleep(interval)
        lag = loop.time() - start - interval
        if lag > threshold:
            log.warning("event loop blocked for %.2f s", lag)


async def start_webapp(main: AppContext) -> web.AppRunner | None:
    """The server on WEBAPP_HOST:WEBAPP_PORT before polling; WEBAPP_PORT=0 (the default): nothing starts."""
    settings = main.settings
    if not settings.webapp_port:
        return None
    runner = web.AppRunner(build_app(main), access_log=None)  # no request lines: initData rides in a header
    await runner.setup()
    try:
        await web.TCPSite(runner, settings.webapp_host, settings.webapp_port).start()
    except OSError:
        await runner.cleanup()
        log.exception("webapp: could not listen on %s:%s", settings.webapp_host, settings.webapp_port)
        return None
    watch = asyncio.create_task(watch_loop(), name="webapp:watch_loop")
    main.extras[STATE] = (runner, watch)
    log.info("webapp: listening on %s:%s", settings.webapp_host, settings.webapp_port)
    return runner


async def stop_webapp(main: AppContext) -> None:
    """In shutdown, before the bases close: no new request, the running ones finish."""
    found = main.extras.pop(STATE, None)
    if found is None:
        return
    runner, watch = found
    watch.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await watch
    await runner.cleanup()
