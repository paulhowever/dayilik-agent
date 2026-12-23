"""AppContext wires settings, storage, ports and services together; tests build it with fakes."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from planner.cal.client import CalDAVCalendar, CalendarPort
from planner.cal.sync import CalendarSync
from planner.clock import Clock
from planner.config import Owner, Settings
from planner.db import Database
from planner.features.base import Feature
from planner.lifecycle import InFlight
from planner.migrations import migrate
from planner.settings import register
from planner.storage import Layout, ensure_backup_key, log_tag, owner_layout, person_layout
from planner.models import Item
from planner.repo import (
    CardsRepo,
    GlossaryRepo,
    ItemsRepo,
    JournalRepo,
    KVSettings,
    MessagesRepo,
    MutesRepo,
    PendingRepo,
    PlanEventsRepo,
    TopicsRepo,
    TurnsRepo,
    UsageRepo,
)
from planner.repo.search import SqliteTextSearch, TextSearch
from planner.repo.vault import VaultIndex
from planner.services.actions import Actions
from planner.services.bus import Event, EventBus, ItemEvent
from planner.services.cards import CardService
from planner.services import hints, rights, subjects
from planner.services.replies import CORE_PENDING, PendingHandler
from planner.services.intake import Intake
from planner.services.metrics import Metrics
from planner.services.notify import Notifier
from planner.services.parse import Parser
from planner.text.glossary import COMMON
from planner.tg import Messenger
from planner.topics import NOTE_ROLES, PLAN_ROLES

if TYPE_CHECKING:
    from planner.services.hints import Discover
    from planner.services.layer_ask import Layer
    from planner.llm.base import LLM
    from planner.scheduler import Scheduler
    from planner.services.access import Access
    from planner.services.subjects import Source
    from planner.tenants import Tenants

log = logging.getLogger(__name__)

_DEFAULT = object()
# What the owner's context hands to another person's (ctx.extras keys): the study layer, the one window into his base
# (features/study/snapshot.py, set by the group feature), and the markets' one poll of the sources for the process
# (the markets feature MarketsHub: quotes and feeds, never his watchlist, thresholds or base).
SHARED_EXTRAS = ("study_layer", "markets_hub")


@dataclass(frozen=True)
class RoutinesApi:
    """What the Mini App's «Рутины» screen calls; the webapp knows no feature.
    overview(ctx) -> [{id, title, rule, rule_text, done, planned, last_done}]; add(ctx, text) -> {id, title,
    rule_text} | {error}; drop(ctx, id, title) -> {removed} | None (no longer there: the list changed)."""

    overview: Callable[[AppContext], Awaitable[list[dict[str, Any]]]]
    add: Callable[[AppContext, str], Awaitable[dict[str, Any]]]
    drop: Callable[[AppContext, int, str], Awaitable[dict[str, Any] | None]]


@dataclass(frozen=True)
class CalendarApi:
    """The Mini App's «Календарь» row over this person's own calendar link; the
    webapp knows no feature and never sees the link. state(ctx) -> {connected, events, failing}; connect(ctx, link) ->
    {text, connected}; disconnect(ctx) -> {text}."""

    state: Callable[[AppContext], Awaitable[dict[str, Any]]]
    connect: Callable[[AppContext, str], Awaitable[dict[str, Any]]]
    disconnect: Callable[[AppContext], Awaitable[dict[str, Any]]]


class AppContext:
    settings: Settings
    person: Owner  # whom this context works for: the owner, or an approved person (his private chat, his own group)
    layout: Layout  # where this context's person keeps his files (planner/storage.py)
    db: Database
    clock: Clock
    tg: Messenger
    llm: LLM
    calendar_port: CalendarPort | None
    items: ItemsRepo
    cards_repo: CardsRepo
    journal: JournalRepo
    messages: MessagesRepo
    glossary: GlossaryRepo
    kv: KVSettings
    topics: TopicsRepo
    usage: UsageRepo
    metrics: Metrics  # what the person used (usage_events): note() from the middleware, services and jobs
    pending: PendingRepo
    mutes: MutesRepo
    plan_events: PlanEventsRepo
    turns: TurnsRepo  # the «бот» chat's dialog memory
    search: TextSearch  # full-text search over stored messages (history questions)
    vault: VaultIndex  # the owner's Obsidian pages from his Mac (data/vault, the vault tool)
    calendar: CalendarSync
    bus: EventBus
    notifier: Notifier
    cards: CardService
    actions: Actions
    parser: Parser
    intake: Intake
    features: list[Feature]
    failed_features: list[str]  # the features that did not start in this context
    pending_handlers: dict[str, PendingHandler]
    scheduler: Scheduler | None
    tenants: Tenants | None  # every person's context: set on the owner's only (app.py), never on another's
    access: Access | None  # requests, consent and exit (app.py): the owner's and every approved person's
    inflight: InFlight  # update handlers and jobs running now: the shutdown waits for them
    extras: dict[str, Any]  # per-feature shared objects (e.g. a whisper model), keyed by feature name
    # Extension points between features (registered in Feature.on_startup):
    # morning_sections: async (ctx, day, shown) -> str | None, appended to the morning plan (e.g. ITMO-day list);
    # shown = ids of the items the plan's «Сегодня», «Дедлайны» and «Тренировка» already list
    morning_sections: list[Callable[[AppContext, date, frozenset[int]], Awaitable[str | None]]]
    # morning_delivered: async (ctx, day) -> None, run after a morning plan went out or was queued past the quiet
    # hours (a section that holds state until it was said clears it here, not while building the text; muted: kept)
    morning_delivered: list[Callable[[AppContext, date], Awaitable[None]]]
    # reminder_rules: async (ctx, item, due, today) -> True (remind today) | False (suppress) | None (default
    # rule); due is the occurrence being reminded about (the next one of a recurring deadline)
    reminder_rules: list[Callable[[AppContext, Item, date, date], Awaitable[bool | None]]]
    # assistant_sections: async (ctx, talk) -> str | None, added to what the «бот» chat model is told; talk is the
    # question with the dialog so far, so a section can stay out when the talk is not about it
    assistant_sections: list[Callable[[AppContext, str], Awaitable[str | None]]]
    # day_sections: async (ctx, day) -> list[str], a feature's lines of that day in another person's /day and /week
    # (services/days: the study layer's classes and work)
    day_sections: list[Callable[[AppContext, date], Awaitable[list[str]]]]
    # onboarding: async (ctx) -> Question | None, a feature's question to another person after his «Согласен»
    # (services/access/wizard: the core orders, sends and stores the step); built anew at every step, sends nothing
    onboarding: list[Callable[[AppContext], Awaitable[object]]]
    # resume: async (ctx) -> None, run in another person's context opened for someone who agreed earlier (at start,
    # after «Разблокировать»), never after «Согласен»: a feature catches up on an onboarding step he never had
    resume: list[Callable[[AppContext], Awaitable[object]]]
    # gym_views: async (ctx, day, full) -> str | None, the owner's plan of the gym for that day: full is the block of
    # the day (or «ближайшая — ср, ноги») for /gym, not full is the day's name only for the morning line (coach)
    gym_views: list[Callable[[AppContext, date, bool], Awaitable[str | None]]]
    # person_buttons: async (ctx) -> (text, callback_data) | None, run in another person's context: a button of a
    # feature on his row of the owner's /users, the person's name added (study: add him to the group's layer)
    person_buttons: list[Callable[[AppContext], Awaitable[tuple[str, str] | None]]]
    # layer_asks[key]: a layer only the owner turns on that a guest may ask for (services/layer_ask: study,
    # coach); registered in both contexts — the guest's state, the owner's turn
    layer_asks: dict[str, Layer]
    # setting_hooks[key]: async (ctx) -> Any, run after save_setting stored that key (classes: the plan follows now);
    # a str it returns is added to the answer (a warning); an exception reaches the command as before
    setting_hooks: dict[str, list[Callable[[AppContext], Awaitable[object]]]]
    # group_trouble: async (ctx, kind, role) -> Any, run when a person's own group refused a summary: «topic» (the
    # topic of that role was deleted: forgotten, the summary went to the next place) or «rights» (it went to his
    # private chat). The forum feature tells him once and offers the fix.
    group_trouble: list[Callable[[AppContext, str, str | None], Awaitable[object]]]
    # capture_roles: async (ctx) -> list[str], the plan topics a feature adds to another person's summary (study:
    # itmo once he joined the group's layer); see plan_roles. The owner's forum has its own (topics.PLAN_ROLES).
    capture_roles: list[Callable[[AppContext], Awaitable[list[str]]]]
    # subject_sources: async (ctx) -> subjects.Source | None, another person's subjects when they are not his own
    # classes (study: the group's names, abbreviations and teachers once he joined); the first one given is his
    subject_sources: list[Callable[[AppContext], Awaitable[Source | None]]]
    # discover: the hints by occasion (services/hints.Discover), the core's first-day ones first; a feature appends
    # its own in on_startup, the engine (hints.offer) keeps the once, the limit and the switch
    discover: list[Discover]
    # study_file: async (ctx, data, media_type) -> dict | str, a file of the Mini App's «Учёба» screen read in memory
    # (the media feature's, webapp/upload; None without it): {"action": chat_actions id | None, "lines": [{kind, head,
    # text}], "notes": [...], "dated": n} or the failure's word (budget, busy, failed, unreadable, type, too_big)
    study_file: Callable[[AppContext, bytes, str], Awaitable[dict[str, Any] | str]] | None
    # portfolio_series: async (ctx, first, end) -> [(day, rubles)], the broker's snapshots in [first, end) with the
    # money put in and taken out since the first one taken off (markets: portfolio.month_series; None without it)
    portfolio_series: Callable[[AppContext, date, date], Awaitable[list[tuple[date, float]]]] | None
    # routines_api: the Mini App's «Рутины» screen over this person's own base (features/proactive; None without it)
    routines_api: RoutinesApi | None
    # calendar_api: the Mini App's «Календарь» row over his own iCal link (the mycal feature; None without it)
    calendar_api: CalendarApi | None
    # markets_example: async (ctx) -> str | None, the markets' block as his morning would carry it with the switch
    # on, asked before he turns it on (the Mini App's «Твоё утро», services/access/setup); None from it: the sources
    # are silent; no hook: no markets here
    markets_example: Callable[[AppContext], Awaitable[str | None]] | None

    @property
    def owner(self) -> Owner:
        """This context's person and his chats: the owner (OWNER_ID, PLANNER_CHAT_ID), or an approved person (his id,
        his own group when he bound one). Read them here, not from settings."""
        return self.person

    @property
    def runs_instance(self) -> bool:
        """The process's host, the owner (OWNER_ID): the process jobs, the groupmates' chat, the access service and
        parse_misses are his; another person's context never has them."""
        return self.person == self.settings.owner

    @property
    def forum(self) -> bool:
        """This person has a planner group with topics (PLANNER_CHAT_ID, a guest's own group), so the forum's plan
        roles; a guest without a group and the solo owner live in a private chat."""
        return self.person.chat_id is not None

    @property
    def chat_id(self) -> int:
        """The chat this context's messages go to and are saved under: the planner group of the owner, else the
        person's private chat (a guest, the solo owner). A message's buttons and rows are keyed by it: never
        `owner.chat_id or 0`, which saves them under a chat the press does not look in."""
        chat_id = self.tg.chat_id
        if chat_id is None:  # BotMessenger refuses to send without a chat: only a hand-made messenger gets here
            raise RuntimeError("the messenger has no chat")
        return chat_id

    @property
    def group_chat(self) -> int | None:
        """The groupmates' chat (GROUP_CHAT_ID, the group feature), only in the owner's context: read it here, not from
        settings."""
        return self.settings.group_chat_id if self.runs_instance else None

    def path(self, name: str) -> Path:
        """A data file of this context's person (tokens, sessions, about.md) in his folder data/users/<id>/: read
        and write it here, not under settings.data_dir by hand."""
        return self.layout.root / name

    def shared_path(self, name: str) -> Path:
        """A data file of the process, not of a person (the deploy's .version and .pinned, the whisper cache)."""
        return Path(self.settings.data_dir) / name

    async def bot_thread(self) -> int | None:
        """The «бот» chat topic, the setting bot_topic (a refused stored value falls back to bot)."""
        return await self.topics.bot_thread(await self.kv.get("bot_topic"))

    async def feed_thread(self) -> int | None:
        """Where summaries go: the feed once it is bound, else the «бот» chat topic."""
        return await self.topics.feed_thread(await self.kv.get("bot_topic"))

    async def plan_roles(self) -> tuple[str, ...]:
        """The plan topics this person's news, moves and parsed lines may go to: a forum's topics (topics.PLAN_ROLES)
        as they are; a private chat (a guest, the solo owner) has no forum: summary and what his features add
        (capture_roles), never a note topic — in his chat a note is one by its meaning."""
        if self.forum:
            return PLAN_ROLES
        added: set[str] = set()
        for hook in self.capture_roles:
            try:
                added.update(await hook(self))
            except Exception:
                log.exception("capture roles %s failed", getattr(hook, "__name__", hook))
        return tuple(r for r in PLAN_ROLES if r == "summary" or (r in added and r not in NOTE_ROLES))


async def build_context(
    settings: Settings,
    *,
    tg: Messenger,
    llm: LLM | None = None,
    calendar_port: Any = _DEFAULT,
    clock: Clock | None = None,
    features: list[Feature] | None = None,
    db: Database | None = None,
    layout: Layout | None = None,
    person: Owner | None = None,
    inflight: InFlight | None = None,
    extras: dict[str, Any] | None = None,
) -> AppContext:
    ctx = AppContext()
    ctx.settings = settings
    ctx.person = person or settings.owner
    ctx.layout = layout or owner_layout(settings)
    ctx.clock = clock or Clock(settings.tz)
    if db is None:
        db = Database(ctx.layout.db)
        await db.connect()
    ctx.db = db
    ctx.tg = tg

    ctx.items = ItemsRepo(db, ctx.clock)
    ctx.cards_repo = CardsRepo(db, ctx.clock)
    ctx.journal = JournalRepo(db, ctx.clock)
    if not ctx.runs_instance:  # another person's base: deleted text is zeroed, not left in the file
        await db.secure_delete()
    ctx.messages = MessagesRepo(db, keeps_raw=partial(rights.keeps_raw_text, ctx))
    ctx.glossary = GlossaryRepo(db)
    ctx.kv = KVSettings(db)
    if ctx.runs_instance:  # before the features start: they read their settings on startup
        from planner.packs import seed_owner

        await seed_owner(ctx)
    ctx.topics = TopicsRepo(db)
    ctx.usage = UsageRepo(db)
    ctx.metrics = Metrics(db, ctx.clock)
    ctx.pending = PendingRepo(db, ctx.clock)
    ctx.mutes = MutesRepo(db)
    ctx.plan_events = PlanEventsRepo(db, ctx.clock)
    ctx.turns = TurnsRepo(db, ctx.clock)
    ctx.search = SqliteTextSearch(db)
    ctx.vault = VaultIndex(db, ctx.layout.vault, ctx.clock.tz)

    if llm is None:
        from planner.llm import build_llm

        llm = build_llm(settings, ctx.usage, ctx.clock)
    ctx.llm = llm

    if calendar_port is _DEFAULT:
        if settings.calendar_configured:
            calendar_port = CalDAVCalendar(
                settings.caldav_url, settings.icloud_username or "", settings.icloud_app_password or "",
                settings.calendar_name, settings.tz,
            )
        else:
            log.warning("iCloud credentials are not set: calendar sync is off")
            calendar_port = None
    ctx.calendar_port = calendar_port
    ctx.calendar = CalendarSync(calendar_port, ctx.items, ctx.clock, busy_on=lambda: ctx.kv.get("busy_calendar"))

    ctx.bus = EventBus()
    ctx.notifier = Notifier(tg=tg, kv=ctx.kv, mutes=ctx.mutes, topics=ctx.topics, db=db, clock=ctx.clock)
    if not ctx.runs_instance and ctx.person.chat_id is not None:  # a person in his own group, not the owner
        ctx.notifier.away = ctx.person.dm_chat

        async def trouble(kind: str, role: str | None) -> None:
            for hook in ctx.group_trouble:
                await hook(ctx, kind, role)

        ctx.notifier.trouble = trouble
    ctx.cards = CardService(ctx)
    ctx.actions = Actions(ctx)
    ctx.parser = Parser(llm=llm, glossary=ctx.glossary, clock=ctx.clock, kv=ctx.kv,
                        roles=None if ctx.forum else ctx.plan_roles, terms=partial(subjects.terms, ctx))
    await ctx.kv.get("training_time")  # the parser reads it synchronously (kv.seen)
    await ctx.kv.get("important_kinds")
    ctx.intake = Intake(ctx)
    ctx.pending_handlers = dict(CORE_PENDING)
    ctx.scheduler = None
    ctx.tenants = None
    ctx.access = None
    ctx.inflight = inflight if inflight is not None else InFlight()  # empty is falsy (len)
    ctx.extras = dict(extras or {})
    ctx.morning_sections = []
    ctx.morning_delivered = []
    ctx.reminder_rules = []
    ctx.assistant_sections = []
    ctx.day_sections = []
    ctx.onboarding = []
    ctx.resume = []
    ctx.person_buttons = []
    ctx.layer_asks = {}
    ctx.gym_views = []
    ctx.setting_hooks = {}
    ctx.group_trouble = []
    ctx.capture_roles = []
    ctx.subject_sources = []
    ctx.discover = [*hints.FIRST_DAY, *hints.CORE]
    ctx.study_file = None
    ctx.portfolio_series = None
    ctx.routines_api = None
    ctx.calendar_api = None
    ctx.markets_example = None

    if features is None:
        from planner.features import load_features
        from planner.packs import instance_feature_names

        features = load_features(instance_feature_names(settings))
    ctx.features = []

    if not ctx.runs_instance:  # seeded owner abbreviations are dropped from another base: its own and the common stay
        await ctx.glossary.drop_seed(keep=COMMON)
    await ctx.glossary.seed(COMMON)
    failed: list[str] = []
    ctx.failed_features = failed
    for feature in sorted(features, key=lambda f: f.priority):  # routers and pre_intake run in this order
        register(*feature.settings(), group=feature.title)
        await migrate(db, feature.name, feature.migrations())  # a broken migration stops the start: data first
        try:
            await feature.on_startup(ctx)
        except Exception:
            # One broken feature must not take the bot down: it runs without it (no router, no jobs, no events).
            log.exception("feature %s failed to start: disabled", feature.name)
            failed.append(feature.name)
            continue
        ctx.features.append(feature)

        async def forward(event: Event, f: Feature = feature) -> None:
            if isinstance(event, ItemEvent):
                await f.on_item_event(ctx, event)
            else:
                await f.on_event(ctx, event)

        ctx.bus.subscribe(forward)
    if failed and ctx.runs_instance:  # someone else's context: never a line in his chat (build_tenant tells the owner)
        try:
            await tg.send(f"⚠️ не запустилось: {', '.join(failed)} — работаю без этого, подробности в логах",
                          thread_id=await ctx.bot_thread())
        except Exception:  # noqa: BLE001 - the report is a bonus, the start goes on
            log.warning("could not report the failed features")
    return ctx


async def build_tenant(
    main: AppContext,
    user_id: int,
    *,
    tg: Messenger,
    features: list[Feature],
    llm: LLM | None = None,
    db: Database | None = None,
    chat_id: int | None = None,
) -> AppContext:
    """An approved person's context: his base and folder (data/users/<id>/), his own group (`chat_id`, the registry
    in common.db: planner/tenants.py) or else his private chat as the chat, the features he has (an explicit list),
    no calendar; the clock and the in-flight work are the process's. A `db` given stays open on a failure (a move
    builds on the base the running context still uses)."""
    settings = main.settings
    layout = person_layout(settings, user_id)
    opened = db is None
    if db is None:
        db = Database(layout.db)
        await db.connect()
    try:
        try:
            ensure_backup_key(layout.root)
        except OSError as exc:  # deploy/localbackup.sh makes it that night: his start goes on
            log.warning("no backup key for %s yet (%s)", log_tag(user_id), type(exc).__name__)
        if llm is None:
            from planner.repo import UsageRepo
            from planner.tenants import tenant_llm

            group = main.tenants.tokens_today if main.tenants is not None else None
            counted = main.tenants.note_tokens if main.tenants is not None else None
            llm = tenant_llm(main, UsageRepo(db), user_id, group_today=group, on_tokens=counted,
                             note=Metrics(db, main.clock).note)
        ctx = await build_context(settings, tg=tg, llm=llm, calendar_port=None, clock=main.clock, features=features,
                                  db=db, layout=layout, person=Owner(user_id, chat_id), inflight=main.inflight.child(),
                                  extras={k: main.extras[k] for k in SHARED_EXTRAS if k in main.extras})
        if ctx.failed_features:
            try:
                failed = ", ".join(ctx.failed_features)
                await main.tg.send(f"⚠️ у {user_id} не запустилось: {failed} — подробности в логах",
                                   thread_id=await main.bot_thread())
            except Exception:  # noqa: BLE001 - the report is a bonus
                log.warning("could not report a tenant's failed features")
        return ctx
    except BaseException:
        if opened:  # a retry (unblock, restart) must not leave one more connection behind
            await db.close()
        raise
