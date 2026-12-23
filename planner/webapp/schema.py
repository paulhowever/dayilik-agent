"""The settings form of the Mini App: what a person may see and its meta, from the registry."""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from planner.services import layer_ask, people_stats, rights
from planner.services.access import views
from planner.services.chat_actions import memory
from planner.settings import REGISTRY, kind_of
from planner.text import guest_settings
from planner.text.dates import WEEKDAY_KEYS
from planner.tenants import DAILY_TOKENS, MONTHLY_TOKENS, group_daily_tokens

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)


async def keys_of(ctx: AppContext) -> list[str]:
    """The keys this person's form lists: those he may change (services/rights) that his base opens (study_hide once
    he joined the group's study: text/guest_settings.NEEDS)."""
    keys = [k for k in rights.visible_keys(ctx) if k in REGISTRY]
    return await guest_settings.open_keys(ctx.kv, keys) if rights.is_person(ctx) else keys


HH_MM = re.compile(r"\d{1,2}:\d{2}")
DAY_KEYS = {"itmo_day", "lab_day"}  # one day of the week or none: a list of days to pick from, not `tue`
DAYS_AT = re.compile(rf"({'|'.join(WEEKDAY_KEYS)})(,({'|'.join(WEEKDAY_KEYS)}))* \d{{1,2}}:\d{{2}}")


def fields_of(values: dict[str, Any], screen: str = "") -> list[dict[str, str]]:
    """His form from his values (values_of: his keys only). A `time` key he keeps in another form (`sun 21:00`
    through /settings) is a text field, so the time control never drops what he wrote; a text key that holds
    «days time» is a schedule, a day key is a day of the week. A screen: only its keys of his,
    so a guest's screen is `screen` ∩ his keys and a key of a feature the instance lacks is not there."""
    out = []
    for key in values:
        spec = REGISTRY[key]
        if screen and spec.screen != screen:
            continue
        kind = kind_of(spec)
        if kind == "time" and not HH_MM.fullmatch(str(values.get(key, ""))):
            kind = "text"
        elif key in DAY_KEYS:
            kind = "weekday"
        elif kind == "text" and DAYS_AT.fullmatch(str(values.get(key, ""))):
            kind = "schedule"  # a feature's own «sun 12:00» (ai_radar_time): the day and the time, as weekly_time
        out.append({"key": key, "title": spec.title, "kind": kind, "screen": spec.screen,
                    "group": spec.group, "doc": spec.doc, "row": spec.row})
    return out


async def values_of(ctx: AppContext) -> dict[str, Any]:
    """His own values from his own base, for his keys only."""
    return {key: await ctx.kv.get(key) for key in await keys_of(ctx)}


def model_name(ctx: AppContext, provider: str) -> str:
    """A provider's model as a person reads it («Claude Haiku»), from the provider and not a constant. On GigaChat a
    person's LLM asks for his own model (planner/tenants.TENANT_MODEL), Claude ignores that name."""
    llm = ctx.llm
    raw = str(getattr(llm.providers[provider], "model", "") or provider)
    if provider == "gigachat" and llm.only_model:
        raw = llm.only_model
    found = re.search(r"claude-([a-z]+)", raw.lower())
    return f"Claude {found[1].capitalize()}" if found else raw


def _tokens(usage: dict[str, tuple[int, int]]) -> int:
    return sum(p + c for p, c in usage.values())


NAME = 32  # the page's CSS cuts a name with «…», the server sends it whole up to here


async def study_of(ctx: AppContext) -> str | None:
    """A guest's «Учёба» row of the main screen: the group's pairs, his own, or none yet — the
    screen is there all the same, with its hint about a photo. None: the instance has no study at all."""
    if not {"study_hide", "classes"} & set(rights.visible_keys(ctx)):
        return None
    if await ctx.kv.get("study_group"):
        return "group"
    return "own" if await ctx.kv.get("classes") else "empty"


async def access_view(ctx: AppContext) -> dict[str, Any]:
    """The main screen's numbers and «Модель и лимиты»: the owner sees his model, calls, tokens and the people's; a
    person only his own percent of his own limits (no other number leaves his own base, no owner's field). Both get
    the count of their own facts («Память · 3 факта»), a person his study row and his requests to the owner."""
    facts = len(memory.kept(await ctx.kv.get("memory_facts")))
    order = ctx.llm.paid_order
    model = model_name(ctx, order[0]) if order else None
    today = ctx.clock.today()
    day = _tokens(await ctx.usage.tokens_between(today, today))
    month = _tokens(await ctx.usage.tokens_between(today.replace(day=1), today))
    if rights.is_person(ctx):
        ceiling = await ctx.llm.limits.day() if ctx.llm.limits is not None else DAILY_TOKENS  # the owner's setting
        monthly = await ctx.llm.limits.month() if ctx.llm.limits is not None else MONTHLY_TOKENS
        return {"kind": "beta", "model": model, "today_pct": min(100, round(100 * day / max(1, ceiling))),
                "month_pct": min(100, round(100 * month / max(1, monthly))), "facts": facts,
                "study": await study_of(ctx), "asks": await layer_ask.view(ctx)}
    places = int(await ctx.kv.get("max_users") or 0)
    left = await ctx.access.places_left() if ctx.access is not None else places - 1
    guests = await ctx.tenants.tokens_today() if ctx.tenants is not None else 0
    waiting = sum(u.status == "pending" for u in list(ctx.access.users.values())) if ctx.access is not None else 0
    return {"kind": "owner", "facts": facts, "model": model, "fallbacks": [model_name(ctx, n) for n in order[1:]],
            "calls_today": await ctx.llm.paid_calls_today(), "calls_limit": ctx.settings.paid_daily_limit,
            "tokens_today": day, "tokens_month": month, "places_used": places - left, "places": places,
            "pending": waiting, "guests_tokens_today": guests, "guests_tokens_limit": await group_daily_tokens(ctx)}


async def people_view(ctx: AppContext) -> dict[str, Any]:
    """The owner's «Люди», by /users' own counting (services/access/views): the places, the
    guests' tokens today, a row for each person in or waiting — the name up to 32 signs, the state, since when, the
    tokens this month. Revoked and blocked people are counts only: their buttons stay in /users. The uid rides along
    for «Пустить» / «Отклонить» and is never shown."""
    places = int(await ctx.kv.get("max_users") or 0)
    view: dict[str, Any] = {"loaded": False, "places_used": 1, "places": places, "room": places > 1,
                            "guests_tokens_today": await ctx.tenants.tokens_today() if ctx.tenants else 0,
                            "guests_tokens_limit": await group_daily_tokens(ctx), "people": [], "revoked": 0,
                            "blocked": 0, "waits": [], "usage": None, "tasks": None}
    acc = ctx.access
    if acc is None:
        return view
    for user in list(acc.users.values()):  # a stranger's /start may add a row while one line awaits
        if user.status == "approved":
            status, tokens = "in" if user.consent_at else "agreeing", await views.month_tokens(acc, user.user_id)
        elif user.status == "pending":
            status, tokens = "pending", None
        else:
            view["revoked" if user.revoked_at else "blocked"] += 1
            continue
        view["people"].append({"uid": user.user_id, "name": user.name[:NAME] or "без имени", "status": status,
                               "since": views.since_day(user), "tokens_month": tokens})
    left = await acc.places_left()
    admin = await admin_view(ctx)
    for one in view["people"]:
        one.update(admin["cards"].get(one["uid"], {}))
    view.update(loaded=acc.loaded, places_used=places - left, room=left > 0, waits=admin["waits"],
                usage=admin["usage"], tasks=await tasks_view(ctx))
    return view


async def tasks_view(ctx: AppContext) -> dict[str, Any] | None:
    """«Задачи» (devpulse's, through ctx.extras: the core never imports a feature); None without the feature, and a
    failure there is a log line, never the screen's."""
    view = ctx.extras.get("dev_tasks")
    if view is None:
        return None
    try:
        return await view(ctx)
    except Exception:
        log.warning("webapp: tasks not read", exc_info=True)
        return None


REFUSALS = 3  # model refusals a day that make a line for the owner


async def admin_view(ctx: AppContext) -> dict[str, Any]:
    """«Ждёт тебя» and «Как пользуются» over «Люди», the owner's «Админка»: numbers from
    the people's usage_events and llm_tokens (services/people_stats), never a text. What waits: a request, three
    model refusals today, a limit hit today, each by name, as /users and the bot's lines already name them. The
    totals: the people in, active within 7 days, tokens and money this month, errors within 7 days; which commands
    — only those FLOOR people used (people_stats.features); the funnel «согласились → первая запись → живы на 7-й
    день» only as a total of FLOOR people or more. `cards`: each person's own row,
    his days with an action of the last 14 and his money this month, by uid."""
    acc, today = ctx.access, ctx.clock.today()
    waits: list[dict[str, Any]] = []
    usage: dict[str, Any] = {"people": 0, "active_week": 0, "tokens_month": 0, "cost_month_usd": 0.0,
                             "errors_week": 0, "features": {}, "funnel": None}
    cards: dict[int, dict[str, Any]] = {}
    if acc is None or ctx.tenants is None:
        return {"waits": waits, "usage": usage, "cards": cards}
    live: list[AppContext] = []
    cost, funnel = 0, [0, 0, 0, 0]  # agreed, recorded since, agreed 7+ days ago, active from his 7th day
    for user in list(acc.users.values()):
        name = user.name[:NAME] or "без имени"
        if user.status == "pending":
            waits.append({"kind": "pending", "uid": user.user_id, "name": name, "n": 1})
            continue
        guest = ctx.tenants.get(user.user_id) if user.status == "approved" and user.consent_at else None
        if guest is None or guest is ctx or not user.consent_at:
            continue
        joined = date.fromisoformat(user.consent_at[:10])
        try:
            day = await people_stats.person(guest, today, today)
            week = await people_stats.person(guest, today - timedelta(days=6), today)
            fortnight = await people_stats.person(guest, today - timedelta(days=13), today)
            month = await people_stats.person(guest, today.replace(day=1), today)
            since = await people_stats.person(guest, joined, today)
            later = await people_stats.person(guest, joined + timedelta(days=7), today) if (
                today - joined).days >= 7 else None
        except Exception:  # his base closed meanwhile (/forget, «Отозвать»): the screen goes on without him
            log.warning("webapp: one base not read for «Админка»", exc_info=True)
            continue
        live.append(guest)
        if day.refused >= REFUSALS:
            waits.append({"kind": "refused", "uid": user.user_id, "name": name, "n": day.refused})
        if day.limit_hits:
            waits.append({"kind": "limit", "uid": user.user_id, "name": name, "n": day.limit_hits})
        usage["active_week"] += 1 if week.days else 0
        usage["errors_week"] += week.errors
        cost += month.cost_microusd
        usage["tokens_month"] += month.tokens
        cards[user.user_id] = {"days_14": fortnight.days, "cost_month_usd": round(month.cost_microusd / 1e6, 2)}
        funnel[0] += 1
        funnel[1] += 1 if since.records else 0
        if later is not None:
            funnel[2] += 1
            funnel[3] += 1 if later.days else 0
    usage.update(people=len(live), cost_month_usd=round(cost / 1e6, 2),
                 features=await people_stats.features(live, today - timedelta(days=29), today),
                 funnel=dict(zip(("agreed", "recorded", "week_old", "alive_d7"), funnel, strict=True))
                 if funnel[0] >= people_stats.FLOOR else None)
    return {"waits": waits, "usage": usage, "cards": cards}
