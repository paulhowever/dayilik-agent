"""Packs: the features an instance has, by the life of its person.

The core never reads a pack: it reads ctx.features, as before. A pack only says which features come together, which
of them a guest of this instance may have and which jobs of theirs he gets. PACKS in .env names the instance's packs
(empty: all of them); the core pack always comes. The owner's personal pack never goes to a guest.
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from planner.config import Settings
    from planner.context import AppContext
    from planner.features.base import Feature, JobSpec

log = logging.getLogger(__name__)

# The loader's order (planner.features.FEATURE_NAMES); the order of routers and pre_intake is Feature.priority.
GLOSSARY_STAMP = "state:owner_glossary"  # which OWNER_GLOSSARY his seeded rows are from
FEATURE_ORDER = ("praise", "media", "proactive", "links", "mail", "rhythm", "markets", "schedule", "sport", "myitmo",
                 "signup", "group", "homework", "board", "study", "coach", "memory", "devpulse", "mycal",
                 "forum", "phrase")  # the phrase last: the morning's last block


@dataclass(frozen=True)
class Pack:
    name: str
    title: str
    features: tuple[str, ...]
    guest_ready: tuple[str, ...] = ()  # features checked on another person's context (tests/test_tenants.py)
    guest_jobs: tuple[str, ...] = ()  # the jobs of those features a guest gets
    personal: bool = False  # the owner's alone, never a guest's
    guest_settings: tuple[str, ...] = ()  # keys a guest of this pack changes (words: text/guest_settings)
    screen: str = ""  # the Mini App screen of its keys (itmo → study)


CORE = "core"
OWNER = "owner"
PACKS: tuple[Pack, ...] = (
    # The core loop (intake, capture, journal, /undo, reminders) is the core's; these are its features.
    # media: his photos, PDFs and xlsx, not voice or records (MediaFeature.takes)
    # praise: a guest's closed deed brings a sticker on his praise_sticker, no words and no clips
    # board: a guest's plan message, three days in his private chat, summary and itmo in his own group; pinned by
    # the bot once (bot_pins), never in the owner's group
    # mycal: his own calendar by its secret iCal link, read only; the owner has iCloud over CalDAV
    # forum: a guest's own group with topics, on his «сделай беседу»; inert for the owner
    Pack(CORE, "Ядро", ("praise", "media", "proactive", "board", "phrase", "mycal", "forum"),
         guest_ready=("praise", "media", "proactive", "mycal", "forum", "board", "phrase"),
         # no evening or week for a guest; his month on the 1st (a picture of his own closed lines)
         guest_jobs=("proactive.morning", "proactive.deadlines", "mycal.sync", "board.daily", "proactive.monthly"),
         guest_settings=("morning_time", "deadlines_time", "monthly_time", "quiet_hours", "hints", "morning_sticker",
                         "praise_sticker", "important_offsets", "important_kinds", "call_name", "phrase_on",
                         "phrase_themes", "bot_pins", "plan_pin_days", "tone", "tone_swear"), screen="time"),
    # schedule: a guest's own weekly classes from a file, synced at start and on the key; no Sunday job
    Pack("itmo", "Учёба ИТМО", ("myitmo", "signup", "homework", "group", "study", "schedule"),
         guest_ready=("study", "schedule"), guest_settings=("study_hide", "classes"), screen="study"),
    # A guest: his own matches after his «включи футбол» (sport, off by default); his teams and the UCL on his keys
    Pack("sport", "Спорт", ("sport",), guest_ready=("sport",), guest_jobs=("sport.sync",),
         guest_settings=("sport", "sport_ucl", "sport_teams"), screen="sport"),
    # A guest: quotes, the morning section and the alert over the process's one poll, after his «включи» (markets_on);
    # no dividends, AI radar or broker
    Pack("money", "Деньги", ("markets",), guest_ready=("markets",), guest_jobs=("markets.alert",),
         guest_settings=("markets_on", "market_morning", "market_crypto", "market_currencies", "market_shares",
                         "market_alert_pct", "market_alert_crypto_pct"), screen="money"),
    # Trainings by somebody's plan: the plan, marks and the red lane; no jobs
    Pack("coach", "Тренировки", ("coach",), guest_ready=("coach",)),
    Pack(OWNER, "Личное владельца", ("rhythm", "mail", "links", "memory", "devpulse"), personal=True),
)
GUEST_PACKS = tuple(p.name for p in PACKS if not p.personal)  # all but the personal ones
_warned: set[str] = set()  # unknown PACKS names, told once per process


def instance_packs(settings: Settings) -> tuple[Pack, ...]:
    """The packs PACKS names, the core always; nothing named: every pack."""
    wanted = {n.strip().lower() for n in settings.packs.split(",") if n.strip()}
    if not wanted:
        return PACKS
    for name in sorted(wanted - {p.name for p in PACKS} - _warned):
        log.warning("PACKS: no pack %r, skipped", name)
        _warned.add(name)
    return tuple(p for p in PACKS if p.name == CORE or p.name in wanted)


def has_pack(settings: Settings, name: str) -> bool:
    return any(p.name == name for p in instance_packs(settings))


def instance_feature_names(settings: Settings) -> tuple[str, ...]:
    """The features of the instance's packs, in the loader's order."""
    names = {f for p in instance_packs(settings) for f in p.features}
    return tuple(n for n in FEATURE_ORDER if n in names)


def _of_guest_packs(attr: str) -> set[str]:
    return {name for p in PACKS if p.name in GUEST_PACKS for name in getattr(p, attr)}


def guest_setting_keys() -> list[str]:
    """The keys a guest changes: those of the guest packs, in the packs' order (rights.visible_keys reads it)."""
    return [k for p in PACKS if p.name in GUEST_PACKS for k in p.guest_settings]


def guest_features(features: list[Feature]) -> list[Feature]:
    """A guest's features: the checked ones of the guest packs, an explicit list (a new feature is off for him)."""
    ready = _of_guest_packs("guest_ready")
    return [f for f in features if f.name in ready]


def guest_jobs(features: list[Feature]) -> list[JobSpec]:
    from planner.scheduler import tenant_core_jobs

    allowed = _of_guest_packs("guest_jobs")
    return tenant_core_jobs() + [j for f in features for j in f.jobs() if j.id in allowed and not j.shared]


# --- the owner's values (the owner's pack, optional: without the file there is no seed) ---

def _owner_values(name: str) -> Any:
    try:
        module = importlib.import_module("planner.packs.owner")
    except ModuleNotFoundError as exc:
        if exc.name != "planner.packs.owner":
            raise
        return {}
    return getattr(module, name)


def owner_seed() -> dict[str, Any]:
    return _owner_values("OWNER_SEED")


def owner_glossary() -> dict[str, str]:
    """His subject abbreviations (the glossary of his base); a copy without his file has none."""
    return _owner_values("OWNER_GLOSSARY")


def _is_owner_pack(ctx: AppContext) -> bool:
    return ctx.runs_instance and has_pack(ctx.settings, OWNER)


def _seeded(ctx: AppContext) -> dict[str, Any]:
    """The seed of this context: the owner's values for the instance owner with his pack, nothing for anyone else."""
    return owner_seed() if _is_owner_pack(ctx) else {}


async def seed_owner(ctx: AppContext) -> None:
    seed = _seeded(ctx)
    if seed:
        await ctx.kv.fill(seed)
    if _is_owner_pack(ctx):  # his abbreviations are his base's only: a guest's glossary starts empty
        glossary = owner_glossary()
        stamp = hashlib.sha256(json.dumps(glossary, sort_keys=True).encode()).hexdigest()[:12]
        changed = await ctx.kv.get(GLOSSARY_STAMP) != stamp  # his pack's abbreviations changed since the last start
        await ctx.glossary.seed(glossary, refresh=changed)
        if changed:
            await ctx.kv.set(GLOSSARY_STAMP, stamp)


def default_for(ctx: AppContext, key: str) -> Any:
    """What «по умолчанию» means in this context: his own value for him, the neutral one for anyone else."""
    from planner.settings import default_of

    seed = _seeded(ctx)
    return copy.deepcopy(seed[key]) if key in seed else default_of(key)
