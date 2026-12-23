"""Feature plug-in contract. Each feature lives in planner/features/<name>/ and exposes `feature`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from aiogram import Router

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.migrations import Migration
    from planner.settings import SettingSpec
    from planner.models import IncomingMessage
    from planner.services.bus import EveningDone, ItemEvent, LinesClosed

JobFunc = Callable[["AppContext"], Awaitable[None]]
T = TypeVar("T")


def ctx_state(ctx: Any, key: str, make: Callable[[], T]) -> T:
    """A feature's per-context state (clients with tokens, locks, debounce tasks), cached in ctx.extras[key].

    A feature object is one per process (features/__init__.py loads `module.feature`), so state kept in `self`
    would be shared by every context built in the process; keep it here instead (like rhythm.store)."""
    if key not in ctx.extras:
        ctx.extras[key] = make()
    return ctx.extras[key]


@dataclass
class JobSpec:
    """A scheduled job. Exactly one of schedule_setting / schedule / interval_seconds is set.

    Schedules look like "08:30", "sun 18:00" or "mon,thu 10:30" (in the bot timezone, TZ).
    schedule_setting names a runtime setting holding such a string (changeable with /settings).
    after_start: run once START_DELAY seconds after the scheduler starts (a first sync after a deploy), as a job:
    never a bare task from on_startup, which nobody awaits on shutdown and tests cannot see.
    shared: one run per process, on the instance's context (a poll of sources everyone reads): never a
    guest's job, whatever his packs list (packs.guest_jobs).
    """

    id: str
    func: JobFunc
    schedule_setting: str | None = None
    schedule: str | None = None
    interval_seconds: int | None = None
    after_start: JobFunc | None = None
    shared: bool = False


@dataclass(frozen=True)
class Route:
    """What a feature's pre_intake decided: consumed (the core parser never sees it) and/or the topic the message
    really belongs to. The intake applies it; nobody edits the shared message."""

    consumed: bool = False
    topic: str | None = None


TAKEN = Route(consumed=True)


class Feature:
    name = "feature"
    # Order of routers and pre_intake, lower first (explicit, not the order of FEATURE_NAMES): the praise sees an
    # audio before media takes it as a file.
    priority = 100

    @property
    def title(self) -> str:
        """The feature's name for people (the group of its settings in the Mini App); by default `name`."""
        return self.name

    def router(self) -> Router | None:
        """aiogram router; included after the core commands and before the card and plain-message routers (features
        in `priority` order), so a too broad handler swallows plain messages: use specific filters."""
        return None

    def gate_router(self) -> Router | None:
        """A router included before the core commands: a chat of the feature's own (the groupmates' chat), whose
        every update it must take, so that no owner command or handler ever answers there."""
        return None

    def jobs(self) -> list[JobSpec]:
        return []

    def help(self) -> list[str]:
        """Lines for /help, e.g. '/mute <топик> — тишина в топике'."""
        return []

    async def guest_help(self, ctx: AppContext) -> list[str]:
        """Lines for another person's /help (the owner's commands are left out after this); by default help()."""
        return self.help()

    def settings(self) -> list[SettingSpec]:
        """This feature's runtime settings (planner/settings.py); registered before on_startup."""
        return []

    def migrations(self) -> list[Migration]:
        """Ordered (name, sql or async fn(db)) changes of this feature's existing tables, each applied once before
        on_startup (planner/migrations.py). A migration of a table on_startup creates must create it first."""
        return []

    async def on_startup(self, ctx: AppContext) -> None:
        """Create tables (ctx.db.apply_schema), register pending handlers (ctx.pending_handlers[kind])."""

    async def on_shutdown(self, ctx: AppContext) -> None:
        """Close own clients and tasks; called after the scheduler and the handlers have stopped."""

    async def pre_intake(self, ctx: AppContext, msg: IncomingMessage) -> Route | None:
        """A Route when the feature handled the message (consumed) or knows its real topic; None to pass.

        Also called for a message in the chat with the bot (services/chat, msg.topic in topics.CHAT_ROLES) before
        the model: there only `consumed` counts. A feature that reads plan topics checks msg.topic first."""
        return None

    async def on_item_event(self, ctx: AppContext, event: ItemEvent) -> None:
        """Called after every item change (accept, edit, done, undo, ...)."""

    async def on_event(self, ctx: AppContext, event: LinesClosed | EveningDone) -> None:
        """Other bus events (LinesClosed: plan lines an edit just closed; EveningDone: «Сделано» in the evening)."""
