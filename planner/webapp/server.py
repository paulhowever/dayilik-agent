
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from planner import logtag
from planner.cal import feed
from planner.services import access_log, assistant, days, layer_ask, memory_graph, rights
from planner.services.access import (CONSENT_FULL, CONSENT_HEAD, CONSENT_INTRO, CONSENT_POINTS, CONSENT_TAIL, NO_PLACE,
                                     NOT_LOADED, OWNER_WORD, requests, setup, wizard)
from planner.services.chat_actions import memory
from planner.services.setting_save import save_setting
from planner.settings import REGISTRY, default_of, kind_of, validate_setting
from planner.storage import log_tag
from planner.text.dates import fmt_day
from planner.text.links import message_link
from planner.webapp import schema, upload
from planner.webapp.auth import AuthError, verify_init_data

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
STATE = "webapp"  # main.extras: (runner, the loop watch)
PLAN_POST = "state:plan_board"  # features/board's own key (the core imports no feature): role -> {id, thread, hash}
INTRO = "state:webapp_intro"
REOPEN = "Открой заново из меню бота"
NO_QUESTION = "вопросов нет"
NO_SETUP = "настройка уже закончена"
MOVED = "вопрос уже другой"
CSP = "default-src 'self'; script-src 'self' https://telegram.org"
SECURITY = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
MAIN: web.AppKey[Any] = web.AppKey("main")
NOW: web.AppKey[Callable[[], float]] = web.AppKey("now")
CTX: web.RequestKey[Any] = web.RequestKey("ctx")  # request: the asker's context
UID: web.RequestKey[int] = web.RequestKey("uid")  # request: the signed uid on the status path (no context)
LIMITS: web.AppKey[Limits] = web.AppKey("limits")
FEEDS: web.AppKey[FeedIndex] = web.AppKey("feeds")
PAGE_ERRORS: web.AppKey[dict[int, float]] = web.AppKey("page_errors")  # uid -> when his page last reported one
FEED_RESCAN = 30.0  # seconds: an unknown token reads the bases at most this often, however many guesses come
FEED_GAP = 10.0  # seconds: one feed is built at most this often; a calendar app polls every few minutes at most
# the only /api/* a signed person without a context reaches; the rest is 403 for him
STRANGER_ROUTES = frozenset({("GET", "/api/status"), ("POST", "/api/consent")})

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
    route = request.match_info.route  # the route the router chose, not the raw path: the two cannot disagree
    where = (route.method, route.resource.canonical if route.resource is not None else "")
    # JSON only, but the file of the «Учёба» screen: its handler checks its type, after the signature and the consent
    if request.method == "POST" and request.content_type != "application/json" and where != ("POST", upload.PATH):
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
    if where in STRANGER_ROUTES:
        return await _stranger(request, handler, uid)
    ctx = main.tenants.person(uid) if main.tenants is not None else (main if main.owner.is_owner(uid) else None)
    if ctx is None or not _consented(main, ctx):
        log.info("webapp: %s is nobody here", log_tag(uid))
        return _error(403, "нет доступа")
    request[CTX] = ctx
    with logtag.tagged(None if ctx is main else log_tag(uid)):
        await _seen(ctx)
        return await ctx.inflight.run(handler(request))


async def _seen(ctx: AppContext) -> None:
    if ctx.access is None or ctx.owner.id is None:
        return
    try:
        await ctx.access.seen(ctx.owner.id)
    except Exception:  # bookkeeping for the 90-day cleanup: never worth his screen
        log.exception("webapp: last_seen not written")


async def _stranger(request: web.Request, handler: Handler, uid: int) -> web.StreamResponse:
    """The «только статус» path: a signed uid, no context. The limits count only
    signed calls: a forged one is 401 before them and takes nothing from anyone."""
    if not request.app[LIMITS].allow(uid, request.app[NOW]()):
        log.info("webapp: %s over the status limit", log_tag(uid))
        return _error(429, "слишком часто, подожди немного")
    request[UID] = uid
    return await request.app[MAIN].inflight.run(handler(request))


class Limits:

    def __init__(self, *, gap: float = 2.0, hourly: int = 30, per_minute: int = 60, max_people: int = 3600) -> None:
        self.gap, self.hourly, self.per_minute, self.max_people = gap, hourly, per_minute, max_people
        self.people: OrderedDict[int, deque[float]] = OrderedDict()
        self.path: deque[float] = deque()

    def allow(self, uid: int, now: float) -> bool:
        stamps = self.people.get(uid)
        if stamps is not None:
            while stamps and now - stamps[0] >= 3600:
                stamps.popleft()
            if len(stamps) >= self.hourly or (stamps and now - stamps[-1] < self.gap):
                return False
        while self.path and now - self.path[0] >= 60:
            self.path.popleft()
        if len(self.path) >= self.per_minute:
            return False
        self.path.append(now)
        if stamps is None:
            stamps = self.people[uid] = deque()
            while len(self.people) > self.max_people:
                self.people.popitem(last=False)
        else:
            self.people.move_to_end(uid)
        stamps.append(now)
        return True


def _status_of(main: AppContext, uid: int) -> str:
    """From the access table in memory only, the way /start decides (services/access/requests.outsider): no base,
    no context. No request, rejected, banned and revoked are all `none` (or all `closed`): nothing tells them apart."""
    if main.owner.is_owner(uid):
        return "in"
    acc = main.access
    if acc is None or not acc.loaded:
        return "closed"
    user = acc.users.get(uid)
    if user is not None and not user.blocked_at(acc.now()):
        if user.active:
            return "in"
        if user.status == "approved":
            return "let_in"
        if user.status == "pending":
            return "pending"
    return "none" if requests.room_for_request(acc) else "closed"


async def _status(request: web.Request) -> web.Response:
    """pending (+ the owner's name), let_in (+ the consent the chat sends and its «Подробнее»), in, none, closed —
    and nothing else: no counts, no rows, no dates, no reasons, no usernames."""
    main = request.app[MAIN]
    found = _status_of(main, request[UID])
    if found == "pending":
        return web.json_response({"status": found, "owner": await _owner_name(main)})
    if found == "let_in":
        # the terms in parts, the same ones the chat's CONSENT is glued from: the app shows head and points as lines
        named = main.access.named_text
        terms = {"intro": await named(CONSENT_INTRO), "head": CONSENT_HEAD,
                 "points": [await named(point) for point in CONSENT_POINTS], "tail": CONSENT_TAIL}
        return web.json_response({"status": found, "terms": terms, "consent_full": await named(CONSENT_FULL)})
    return web.json_response({"status": found})


async def _owner_name(main: AppContext) -> str:
    return str(await main.kv.get("owner_name") or "").strip() or OWNER_WORD


async def _consent(request: web.Request) -> web.Response:
    """«Согласен» from the app: only from let_in, only {"yes": true}, and exactly the chat's button
    (Access.outsider_button with acc:yes — its lock, its checks, his context, the owner's line, the welcome). Already
    in: nothing happens. No request is ever made here: the one door is /start."""
    main, uid = request.app[MAIN], request[UID]
    found = _status_of(main, uid)
    if found == "in":
        return web.json_response({"status": found})
    if found != "let_in":
        log.info("webapp: %s consent refused (%s)", log_tag(uid), found)
        return _error(403, "нет доступа")
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "не JSON")
    if not isinstance(body, dict) or set(body) != {"yes"} or body["yes"] is not True:
        return _error(400, 'нужно {"yes": true}')
    await main.access.outsider_button(uid, "acc:yes", None)
    log.info("webapp: %s agreed in the app", log_tag(uid))
    return web.json_response({"status": _status_of(main, uid)})


async def _headers(request: web.Request, response: web.StreamResponse) -> None:
    response.headers.update(SECURITY)
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"


async def _me(request: web.Request) -> web.Response:
    ctx = request[CTX]
    owner = ctx is request.app[MAIN]
    host = ""
    if owner:
        name = str(await ctx.kv.get("owner_name") or "").strip() or "владелец"
    else:
        name = ctx.access.users[ctx.owner.id].name
        host = str(await request.app[MAIN].kv.get("owner_name") or "").strip() or "владелец"
        await ctx.metrics.note("app", "open")
    screens = ["time", "access", "all"] if owner else ["time", "access"]
    body = {"owner": owner, "name": name, "screens": screens, "intro": not await ctx.kv.get(INTRO),
            "wizard": await setup.is_open(ctx)}
    return web.json_response(body if owner else {**body, "host": host})


async def _question(ctx: AppContext) -> dict[str, Any] | None:
    if await wizard.step(ctx) in (None, wizard.BEGIN, wizard.DONE):
        return None
    shown = await wizard.view(ctx) if ctx.access is not None else None
    if shown is not None and ctx.access is not None:
        shown["text"] = await ctx.access.named_text(str(shown["text"]))
    return shown


async def _wizard(request: web.Request) -> web.Response:
    shown = await _question(request[CTX])
    return web.json_response(shown) if shown is not None else _error(409, NO_QUESTION)


async def _wizard_press(request: web.Request) -> web.Response:
    """His tap in the app: {"key", "choice"} is the chat's button «wiz:<key>:<choice>» itself (wizard_press, then go_on:
    the chat's one message follows to his step, after the last one to the summary), {"back": true} the question before.
    The first answer is «Начать» too. 409: not the step he is on (the chat moved it) — the app asks again. The answer
    is the next question, or the summary's line."""
    ctx = request[CTX]
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "не JSON")
    back = body == {"back": True}
    if not back and not (isinstance(body, dict) and set(body) == {"key", "choice"}
                         and all(isinstance(v, str) for v in body.values())):
        return _error(400, "нужны key и choice или back")
    access, shown = ctx.access, await _question(ctx)
    if access is None or shown is None:
        return _error(409, NO_QUESTION)
    reply = None
    if back:
        moved = await wizard.back(ctx)
    else:
        # only the question on his screen and a choice of its own: never the chat's «Начать» alone
        if body["key"] != shown["key"] or body["choice"] not in {wizard.SKIP, *(c for _, c in shown["options"])}:
            return _error(409, MOVED)
        if await wizard.step(ctx) == wizard.BEGIN:
            await access.wizard_press(ctx, wizard.BEGIN, wizard.GO)
        reply = await access.wizard_press(ctx, body["key"], body["choice"])
        moved = reply is not None
    await access.go_on(ctx)
    if reply is not None and reply.after is not None:
        await reply.after(ctx)
    if not moved:
        return _error(409, MOVED)
    log.info("webapp: %s wizard %s", log_tag(ctx.owner.id), "back" if back else "answer")
    shown = await _question(ctx)
    return web.json_response(shown or {"done": True, "summary": wizard.outcome(await wizard.kept(ctx))})


async def _setup(request: web.Request) -> web.Response:
    shown = await setup.view(request[CTX])
    return web.json_response(shown) if shown is not None else _error(409, NO_SETUP)


async def _setup_done(request: web.Request) -> web.Response:
    """Its «Готово»: {"time", "name", "markets"} written at once (one /undo) and the setup ended (services/access/
    setup.finish). Nothing in the body names a person: the context is the signed id's. The log holds no value."""
    ctx = request[CTX]
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "не JSON")
    try:
        ended = await setup.finish(ctx, body)
    except ValueError as exc:
        log.info("webapp: %s setup refused by its rule", log_tag(ctx.owner.id))
        return _error(400, str(exc))
    if not ended:
        return _error(409, NO_SETUP)
    log.info("webapp: %s finished the setup", log_tag(ctx.owner.id))
    return web.json_response({"done": True})


async def _schema(request: web.Request) -> web.Response:
    ctx = request[CTX]
    screen = request.query.get("screen", "")
    if screen == "all" and rights.is_person(ctx):
        return _error(403, "нет доступа")
    fields = schema.fields_of(await schema.values_of(ctx), "" if screen == "all" else screen)
    return web.json_response({"fields": fields})


async def _settings(request: web.Request) -> web.Response:
    return web.json_response({"values": await schema.values_of(request[CTX])})


async def _access(request: web.Request) -> web.Response:
    return web.json_response(await schema.access_view(request[CTX]))


async def _change(request: web.Request) -> web.Response:
    ctx = request[CTX]
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "не JSON")
    if not isinstance(body, dict) or not isinstance(body.get("key"), str) or "value" not in body:
        return _error(400, "нужны key и value")
    key, value = body["key"], body["value"]
    if not rights.can_edit(ctx, key):
        log.info("webapp: %s may not change %s", log_tag(ctx.owner.id), key)
        return _error(403, "эту настройку здесь не поменять")
    if "was" in body and (now := await ctx.kv.get(key)) != body["was"]:
        log.info("webapp: %s %s changed since the screen", log_tag(ctx.owner.id), key)
        return web.json_response({"error": "Уже поменялось — показал как сейчас", "value": now}, status=409)
    if value == "off" and isinstance(default_of(key), list):
        value = []
    if kind_of(REGISTRY[key]) == "json" and isinstance(value, str) and value.strip() not in ("", "off"):
        try:  # a JSON field comes as its text; the rule then judges what it holds
            value = json.loads(value)
        except ValueError:
            return _error(400, "не JSON: проверь скобки и кавычки")
    try:
        value = validate_setting(key, value, await ctx.kv.get(key))
    except ValueError as exc:
        log.info("webapp: %s %s refused by its rule", log_tag(ctx.owner.id), key)
        return _error(400, str(exc))
    notes = await save_setting(ctx, key, value)
    log.info("webapp: %s changed %s", log_tag(ctx.owner.id), key)
    value = await ctx.kv.get(key)  # as its hooks left it: sport_teams gets the ids of his names
    return web.json_response({"key": key, "value": value, "notes": notes})


PAGE_ERROR = 300  # characters of the page's error kept in the log
PAGE_ERROR_GAP = 60.0  # seconds: a page that breaks on every «Повторить» writes one line a minute


async def _page_error(request: web.Request) -> web.Response:
    ctx = request[CTX]
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "не JSON")
    text = body.get("error") if isinstance(body, dict) else None
    if not isinstance(text, str):
        return _error(400, "нужен error")
    uid, now, last = ctx.owner.id or 0, request.app[NOW](), request.app[PAGE_ERRORS]
    if now - last.get(uid, float("-inf")) >= PAGE_ERROR_GAP:
        last[uid] = now
        log.warning("webapp: %s page error: %r", log_tag(ctx.owner.id), text[:PAGE_ERROR])
    return web.json_response({})


async def _undo(request: web.Request) -> web.Response:
    ctx = request[CTX]
    restored, settings, stale, kept = await ctx.actions.undo_last()
    log.info("webapp: %s undo (%d items, keys %s, stale %s, kept %d)", log_tag(ctx.owner.id), len(restored), settings,
             stale, len(kept))
    return web.json_response({"settings": {k: await ctx.kv.get(k) for k in settings}, "stale": stale,
                              "items": [i.title for i in restored], "kept": [i.title for i in kept]})


SEEN_ALWAYS = ("постоянное расписание (пары, тренировки)", "то, что просил запомнить",
               f"план на {assistant.PLAN_DAYS} дней", "последние заметки")


def _day(at: object, today: date) -> str:
    try:
        day = date.fromisoformat(str(at)[:10])
    except ValueError:
        return ""
    return f"{day:%d.%m}" + (f".{day.year}" if day.year != today.year else "")


async def _memory(request: web.Request) -> web.Response:
    ctx = request[CTX]
    today = ctx.clock.today()
    facts = memory.kept(await ctx.kv.get("memory_facts"))  # his own words first, then what the bot noticed
    numbered = [{"n": n, "text": str(f["text"]), "at": _day(f.get("at", ""), today), "inferred": memory.is_inferred(f)}
                for n, f in enumerate(facts, 1)]
    links = len(await ctx.kv.get("class_links") or {})
    person = rights.is_person(ctx)
    notes = await assistant.notes_text(ctx, full=True)
    lines = notes.splitlines()[1:] if notes else []
    sections: list[dict[str, Any]] = [
        {"id": "facts", "title": "Просил запомнить", "facts": [f for f in numbered if not f["inferred"]]},
        {"id": "noticed", "title": "Заметил сам", "facts": [f for f in numbered if f["inferred"]]}]
    if not person:
        profile = assistant.about_text(ctx)
        sections.append({"id": "profile", "title": "Профиль", "text": profile})
        log.info("webapp: %s memory, profile %d chars", log_tag(ctx.owner.id), len(profile))
    if person:
        sections.append({"id": "looked", "title": access_log.TITLE, "lines": await access_log.lines(ctx)})
    sections += [{"id": "notes", "title": "Заметки за 90 дней", "lines": lines},
                 {"id": "sees", "title": "Что бот видит каждый раз",
                  "lines": ["роль бота", *([] if person else ["профиль"]), *SEEN_ALWAYS]}]
    return web.json_response({"facts": numbered, "links": links, "sections": sections})


async def _forget(request: web.Request) -> web.Response:
    ctx = request[CTX]
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "не JSON")
    if isinstance(body, dict) and "point" in body:
        return await _forget_point(ctx, body["point"])
    which = body.get("forget") if isinstance(body, dict) else None
    if which == "all":
        count = await memory.forget_all(ctx)
        log.info("webapp: %s forgot all %d facts", log_tag(ctx.owner.id), count)
        return web.json_response({"forgot": count})
    if isinstance(which, bool) or not isinstance(which, int) or which < 1 \
            or not isinstance(body.get("text"), str):
        return _error(400, "нужны forget (номер или all) и text")
    try:
        text = await memory.forget(ctx, which, body["text"])
    except memory.ListChanged:
        return _error(409, "список поменялся, обнови")
    log.info("webapp: %s forgot fact %d", log_tag(ctx.owner.id), which)
    return web.json_response({"forgot": text})


async def _forget_point(ctx: AppContext, point: object) -> web.Response:
    """A point of the map (GET /api/memory/graph): a fact-point is that fact forgotten, as by its number (one journal
    group /undo takes back); a subject, a habit, a topic or a note's theme is not forgotten here (400). A fact that is
    no longer his is 409. The log holds no text."""
    if not isinstance(point, str) or point.partition(":")[0] not in memory_graph.FORGETTABLE:
        return _error(400, "это здесь не забыть")
    found = memory_graph.fact_of(await ctx.kv.get("memory_facts"), point)
    if found is None:
        return _error(409, "список поменялся, обнови")
    try:
        await memory.forget(ctx, *found)
    except memory.ListChanged:
        return _error(409, "список поменялся, обнови")
    log.info("webapp: %s forgot a point", log_tag(ctx.owner.id))
    return web.json_response({"forgot": point})


async def _routines(request: web.Request) -> web.Response:
    """His routines, from his own base through the feature's hook; 404 where the
    instance has no proactive feature."""
    ctx = request[CTX]
    if ctx.routines_api is None:
        return _error(404, "рутин здесь нет")
    return web.json_response({"routines": await ctx.routines_api.overview(ctx)})


async def _routine_change(request: web.Request) -> web.Response:
    """{"add": phrase} — read as a line of the plan, 400 with its error when there is no repeat; {"remove": id,
    "title": what he saw} — dropped as /routines rm does, 409 when the list changed since. One journal group each
    («Отменить» = /api/undo). The log holds no text."""
    ctx = request[CTX]
    api = ctx.routines_api
    if api is None:
        return _error(404, "рутин здесь нет")
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "не JSON")
    if not isinstance(body, dict):
        return _error(400, "нужны add или remove и title")
    if isinstance(body.get("add"), str):
        got = await api.add(ctx, body["add"])
        if "error" in got:
            return web.json_response(got, status=400)
        log.info("webapp: %s added routine %s", log_tag(ctx.owner.id), got["id"])
        return web.json_response(got)
    which = body.get("remove")
    if isinstance(which, bool) or not isinstance(which, int) or not isinstance(body.get("title"), str):
        return _error(400, "нужны add или remove и title")
    removed = await api.drop(ctx, which, body["title"])
    if removed is None:
        return _error(409, "список поменялся, обнови")
    log.info("webapp: %s removed routine %d", log_tag(ctx.owner.id), which)
    return web.json_response(removed)


async def _calendar(request: web.Request) -> web.Response:
    ctx = request[CTX]
    if ctx.calendar_api is None:
        return _error(404, "календаря здесь нет")
    return web.json_response(await ctx.calendar_api.state(ctx))


async def _calendar_change(request: web.Request) -> web.Response:
    """{"link": his secret iCal link} — read and kept as his message in private would be (400 with the reason when it
    is no link or does not open); {"off": true} — forgotten, the link and the events. The answer and the log hold no
    link."""
    ctx = request[CTX]
    api = ctx.calendar_api
    if api is None:
        return _error(404, "календаря здесь нет")
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "не JSON")
    if isinstance(body, dict) and body.get("off") is True:
        log.info("webapp: %s turned his calendar off", log_tag(ctx.owner.id))
        return web.json_response({**await api.disconnect(ctx), **await api.state(ctx)})
    if not isinstance(body, dict) or not isinstance(body.get("link"), str) or len(body["link"]) > 2048:
        return _error(400, "нужны link или off")
    got = await api.connect(ctx, body["link"])
    log.info("webapp: %s calendar link %s", log_tag(ctx.owner.id), "kept" if got["connected"] else "refused")
    if not got["connected"]:
        return _error(400, got["text"])
    return web.json_response({"text": got["text"], **await api.state(ctx)})


ASK_REFUSED = {"on": "уже включено", "asked": "запрос уже отправлен"}


async def _layer_ask(request: web.Request) -> web.Response:
    ctx = request[CTX]
    key, verb = request.match_info["layer"], request.match_info["verb"]
    if not rights.is_person(ctx):
        return _error(403, "это просьба гостя")
    layer = ctx.layer_asks.get(key)
    if layer is None:
        return _error(404, "этого здесь нет")
    if verb == "ask":
        why = await layer_ask.ask(ctx, key)
        if why is not None:
            return _error(409, ASK_REFUSED.get(why, "этого здесь нет"))
    elif not await layer_ask.cancel(ctx, key):
        return _error(409, "запроса нет")
    log.info("webapp: %s %s %s", log_tag(ctx.owner.id), verb, key)
    return web.json_response(await layer_ask.state(ctx, layer))


async def _graph(request: web.Request) -> web.Response:
    ctx = request[CTX]
    body = await memory_graph.build(ctx)
    if rights.is_person(ctx):
        body["looked"] = {"title": access_log.TITLE, "lines": await access_log.lines(ctx)}
    log.info("webapp: %s graph, %d themes", log_tag(request[CTX].owner.id), len(body["themes"]))
    return web.json_response(body)


async def _people(request: web.Request) -> web.Response:
    ctx = request[CTX]
    if rights.is_person(ctx):
        return _error(403, "нет доступа")
    return web.json_response(await schema.people_view(ctx))


async def _decide(request: web.Request) -> web.Response:
    ctx = request[CTX]
    if rights.is_person(ctx):
        return _error(403, "нет доступа")
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "не JSON")
    uid = body.get("uid") if isinstance(body, dict) else None
    action = body.get("action") if isinstance(body, dict) else None
    if isinstance(uid, bool) or not isinstance(uid, int) or action not in ("ok", "no", "revoke", "wipe"):
        return _error(400, "нужны uid и action: ok, no, revoke или wipe")
    if ctx.access is None:
        return _error(503, NOT_LOADED)
    if action in ("revoke", "wipe"):
        if uid == ctx.owner.id:
            return _error(400, "себя не отозвать")
        answer = await ctx.access.revoke(uid, wipe=action == "wipe")
        log.info("webapp: %s %s on %s", log_tag(ctx.owner.id), action, log_tag(uid))
        return web.json_response({"done": answer})
    line, answer = await ctx.access.decide(uid, action)
    if line is None:
        log.info("webapp: %s %s on %s refused", log_tag(ctx.owner.id), action, log_tag(uid))
        return _error(503 if answer == NOT_LOADED else 400 if answer == NO_PLACE else 409, answer)
    log.info("webapp: %s %s on %s", log_tag(ctx.owner.id), action, log_tag(uid))
    return web.json_response({"done": answer})


async def _today(request: web.Request) -> web.Response:
    ctx = request[CTX]
    got = await days.today(ctx)
    label = fmt_day(date.fromisoformat(got["day"]))
    post = None if rights.is_person(ctx) else await _plan_post(ctx)
    return web.json_response({**got, "label": label, "post": post})


async def _plan_post(ctx: AppContext) -> str | None:
    board, chat = await ctx.kv.get(PLAN_POST), ctx.tg.chat_id
    post = board.get("summary") if isinstance(board, dict) else None
    if not chat or not isinstance(post, dict) or not post.get("id"):
        return None
    try:
        thread = int(post["thread"]) if post.get("thread") else None
        return message_link(chat, int(post["id"]), thread)
    except (TypeError, ValueError):
        return None


async def _intro(request: web.Request) -> web.Response:
    await request[CTX].kv.set(INTRO, True)
    return web.json_response({"intro": False})


class FeedIndex:
    """token -> uid of the calendar feeds, read from the bases. The feed has no signature, so a miss must cost
    nothing: the bases are read again at most every FEED_RESCAN seconds, and a guess between reads is a plain 404.
    The base stays the truth: a hit is checked against his stored token before anything is served."""

    def __init__(self) -> None:
        self.uids: dict[str, int] = {}
        self.scanned = float("-inf")
        self.built: dict[int, float] = {}  # uid -> when his feed was last built

    async def find(self, main: AppContext, token: str, now: float) -> AppContext | None:
        uid = self.uids.get(token)
        if uid is None and now - self.scanned >= FEED_RESCAN:
            self.scanned = now
            people = main.tenants.contexts() if main.tenants is not None else [main]
            self.uids = {t: p.owner.id for p in people if (t := await feed.token_of(p)) and p.owner.id is not None}
            uid = self.uids.get(token)
        if uid is None:
            return None
        ctx = main.tenants.person(uid) if main.tenants is not None else main
        if ctx is None or not _consented(main, ctx) or not feed.same(token, await feed.token_of(ctx)):
            self.uids.pop(token, None)  # a new link, «off», revoked or gone
            return None
        return ctx


async def _feed(request: web.Request) -> web.Response:
    """A person's calendar feed (cal/feed.py): the token in the address is the only lock, as a calendar app sends no
    initData. Whose it is comes from the bases, never from the address; the same consent as the Mini App. An unknown
    token, «off» and a revoked person all look alike: 404."""
    main, now, index = request.app[MAIN], request.app[NOW](), request.app[FEEDS]
    ctx = await index.find(main, request.match_info["token"], now)
    if ctx is None:
        return web.Response(status=404, text="not found")
    uid = ctx.owner.id or 0  # never None here: the index holds only people with an id
    if now - index.built.get(uid, float("-inf")) < FEED_GAP:
        return web.Response(status=429, text="later", headers={"Retry-After": str(int(FEED_GAP))})
    index.built[uid] = now
    body = await ctx.inflight.run(feed.feed_text(ctx))
    return web.Response(text=body, content_type="text/calendar", charset="utf-8",
                        headers={"Cache-Control": "private, max-age=300"})


async def _index(_: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "index.html")


def build_app(main: AppContext, *, now: Callable[[], float] = time.time) -> web.Application:
    app = web.Application(middlewares=[_guard], client_max_size=64 * 1024)
    app[MAIN] = main
    app[NOW] = now
    app[LIMITS] = Limits()
    app[PAGE_ERRORS] = {}
    app[FEEDS] = FeedIndex()
    app.on_response_prepare.append(_headers)
    app.router.add_get("/", _index)
    app.router.add_get(f"/cal/{{token:{feed.TOKEN_RE}}}.ics", _feed)  # outside /api: no initData (_guard)
    app.router.add_static("/static/", STATIC)
    app.router.add_get("/api/me", _me)
    app.router.add_get("/api/schema", _schema)
    app.router.add_get("/api/settings", _settings)
    app.router.add_get("/api/access", _access)
    app.router.add_post("/api/settings", _change)
    app.router.add_get("/api/memory", _memory)
    app.router.add_post("/api/memory", _forget)
    app.router.add_get("/api/memory/graph", _graph)
    app.router.add_get("/api/routines", _routines)
    app.router.add_get("/api/today", _today)
    app.router.add_post("/api/routines", _routine_change)
    app.router.add_get("/api/calendar", _calendar)
    app.router.add_post("/api/calendar", _calendar_change)
    app.router.add_get("/api/people", _people)
    app.router.add_post("/api/people", _decide)
    app.router.add_post("/api/undo", _undo)
    app.router.add_post("/api/error", _page_error)
    app.router.add_post("/api/intro", _intro)
    app.router.add_get("/api/status", _status)
    app.router.add_post("/api/consent", _consent)
    app.router.add_get("/api/wizard", _wizard)
    app.router.add_post("/api/wizard", _wizard_press)
    app.router.add_get("/api/setup", _setup)
    app.router.add_post(r"/api/{layer:gym|study}/{verb:ask|cancel}", _layer_ask)
    app.router.add_post("/api/setup", _setup_done)
    upload.add_routes(app)  # the «Учёба» screen's file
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
