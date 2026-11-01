
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from html import escape
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.models import STAGE_LABELS, Item, ItemStatus, ItemType, Stage
from planner.repo.misc import validate_setting
from planner.services.actions import NEXT_STAGE
from planner.topics import NO_LLM_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

KINDS = ("hide_lessons", "remember", "setting", "done")
SETTINGS_ALLOWED = {
    "ping_stickers": "пак стикеров к пингам записи (имя пака или off)",
    "praise": "похвала за вычеркнутые пункты (true/false)",
    "praise_sound": "звук после похвалы (true/false)",
    "market_morning": "рынки в утреннем плане (true/false)",
    "market_alert_pct": "порог алерта по акциям в процентах",
    "market_alert_crypto_pct": "порог алерта по крипте в процентах",
    "sport": "футбол в плане (true/false)",
    "sport_ucl": "вся Лига чемпионов, а не только его команды (true/false)",
    "ask_mood": "вопрос «оценка дня» вечером (true/false)",
    "morning_time": "время утреннего плана, ЧЧ:ММ",
    "evening_time": "время вечерней проверки, ЧЧ:ММ",
    "quiet_hours": "тихие часы, например 23:30-08:00",
    "training_time": "время тренировки по умолчанию, ЧЧ:ММ",
    "gym_days": "дни зала, например вт,чт",
}
MAX_FACTS = 30
WEEKDAY_WORDS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
WEEKDAY_SYNONYMS = {
    "пон": "пн", "понедельник": "пн", "вто": "вт", "вторник": "вт", "сре": "ср", "среда": "ср", "среду": "ср",
    "чет": "чт", "четверг": "чт", "пят": "пт", "пятница": "пт", "пятницу": "пт", "суб": "сб", "субб": "сб",
    "суббота": "сб", "субботу": "сб", "субботам": "сб", "вос": "вс", "воскресенье": "вс", "воскресеньям": "вс",
}
WORD_SYNONYMS = {"питон": "python", "питону": "python", "пайтон": "python",
                 "лабы": "лаба", "лабораторная": "лаба", "лабораторные": "лаба", "лаб": "лаба", "лекции": "лекция",
                 "практики": "практика", "практику": "практика"}
DONE_SCORE = 0.5


def prompt_part() -> str:
    keys = "; ".join(f"{k} — {v}" for k, v in SETTINGS_ALLOWED.items())
    return f"""…





{keys}…



"""


@dataclass(frozen=True)
class Proposed:
    kind: str
    arg: str


def _setting_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def normalize(kind: str, arg: str) -> Proposed | None:
    """The action as the bot will apply it, or None when the model's proposal is not acceptable."""
    arg = " ".join(str(arg or "").split())
    if kind == "hide_lessons":
        words = [WEEKDAY_SYNONYMS.get(w, WORD_SYNONYMS.get(w, w)) for w in arg.lower().replace(",", " ").split()]
        rule = " ".join(dict.fromkeys(words))
        if not rule or len(rule) > 80 or all(w in WEEKDAY_WORDS for w in rule.split()):
            return None
        return Proposed(kind, rule)
    if kind == "remember":
        return Proposed(kind, arg[:300]) if arg else None
    if kind == "done":  # the words of a title; reply() swaps them for the id of the item they match
        return Proposed(kind, arg[:120]) if _words(arg) else None
    if kind == "setting":
        key, _, raw = arg.partition(" ")
        if key not in SETTINGS_ALLOWED or not raw:
            return None
        try:
            value = validate_setting(key, _setting_value(raw))
        except ValueError:
            return None
        return Proposed(kind, f"{key} {json.dumps(value, ensure_ascii=False)}")
    return None


def describe(p: Proposed) -> str:
    if p.kind == "hide_lessons":
        return f"не показывать пары «{escape(p.arg)}»"
    if p.kind == "remember":
        return f"запомнить: «{escape(p.arg)}»"
    key, _, value = p.arg.partition(" ")
    return f"настройка {escape(key)} = {escape(value)}"


async def propose(ctx: AppContext, p: Proposed) -> InlineKeyboardMarkup:
    action_id = await ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, ?)",
                                     (p.kind, p.arg, ctx.clock.now().isoformat()))
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да", callback_data=f"ia:{action_id}:y"),
        InlineKeyboardButton(text="✖ Нет", callback_data=f"ia:{action_id}:n"),
    ]])


async def resolve(ctx: AppContext, action_id: int, accept: bool) -> str:
    # Read and decide in one transaction: of two quick taps only the first finds it pending and applies it.
    async with ctx.db.transaction():
        row = await ctx.db.fetchone("SELECT kind, arg, state FROM chat_actions WHERE id = ?", (action_id,))
        if row is None or row["state"] != "pending":
            return "<i>уже решено</i>"
        await ctx.db.execute("UPDATE chat_actions SET state = ? WHERE id = ?",
                             ("done" if accept else "cancelled", action_id))
    if not accept:
        return "<i>ок, ничего не меняю</i>"
    try:
        return await _apply(ctx, Proposed(row["kind"], row["arg"]))
    except Exception:  # not applied: the button works again
        await ctx.db.execute("UPDATE chat_actions SET state = 'pending' WHERE id = ?", (action_id,))
        raise


async def _apply(ctx: AppContext, p: Proposed) -> str:
    if p.kind == "done":
        return await _close(ctx, int(p.arg))
    if p.kind == "hide_lessons":
        rules = [str(r) for r in await ctx.kv.get("myitmo_hide") or []]
        if p.arg not in rules:
            await ctx.kv.set("myitmo_hide", [*rules, p.arg])
        feature = next((f for f in ctx.features if f.name == "myitmo"), None)
        if feature is not None:
            try:
                await feature.sync_job(ctx)  # type: ignore[attr-defined]
            except Exception:  # the rule is saved; the next sync applies it anyway
                log.exception("sync after a hide rule failed")
        return f"✅ <i>скрываю пары «{escape(p.arg)}» (список: /myitmo hide)</i>"
    if p.kind == "remember":
        facts = list(await ctx.kv.get("memory_facts") or [])
        facts.append({"text": p.arg, "at": ctx.clock.now().date().isoformat()})
        await ctx.kv.set("memory_facts", facts[-MAX_FACTS:])
        return "✅ <i>запомнил (список: /memory)</i>"
    key, _, raw = p.arg.partition(" ")
    value = validate_setting(key, _setting_value(raw))  # checked again: the list or the rules may have changed
    await ctx.kv.set(key, value)
    if ctx.scheduler is not None:
        await ctx.scheduler.reschedule()
    return f"✅ <i>{escape(key)} = {escape(json.dumps(value, ensure_ascii=False))}</i>"


async def facts_text(ctx: AppContext) -> str | None:
    facts = [f for f in await ctx.kv.get("memory_facts") or [] if isinstance(f, dict) and f.get("text")]
    if not facts:
        return None
    return "Он просил запомнить:\n" + "\n".join(f"- {f['text']} ({f.get('at', '')})" for f in facts)


async def memory_command(ctx: AppContext, args: str) -> str:
    """/memory — what the bot remembers about him; /memory -2 — forget fact 2; /memory clear — forget all."""
    facts = list(await ctx.kv.get("memory_facts") or [])
    arg = args.strip()
    if arg == "clear":
        await ctx.kv.set("memory_facts", [])
        return "Забыл всё, что ты просил запомнить."
    if arg.startswith("-") and arg[1:].isdigit() and 1 <= int(arg[1:]) <= len(facts):
        gone = facts.pop(int(arg[1:]) - 1)
        await ctx.kv.set("memory_facts", facts)
        return f"Забыл: «{escape(str(gone.get('text', '')))}»"
    if not facts:
        return "Пока ничего не запоминал. Напиши в «бот», например: «запомни: зал теперь вт и чт»."
    lines = [f"{n}. {escape(str(f.get('text', '')))}" for n, f in enumerate(facts, 1)]
    return "🧠 <b>Помню</b>\n" + "\n".join(lines) + "\n<i>/memory -2 — забыть пункт, /memory clear — всё</i>"


async def lessons_matched(ctx: AppContext, rule: str) -> list[str]:
    """The upcoming my.itmo lessons a hide rule would catch, as «сб, 31 окт 15:30 Title» (empty: no title fits)."""
    from planner.features.myitmo.service import hidden_by, is_myitmo
    from planner.models import ItemStatus
    from planner.text.dates import fmt_day

    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], start_from=ctx.clock.now())
    found = sorted((i for i in items if is_myitmo(i) and i.start_at and hidden_by(i, [rule], ctx.clock.tz)),
                   key=lambda i: i.start_at)  # type: ignore[arg-type,return-value]
    return [f"{fmt_day(ctx.clock.local(i.start_at).date())} {ctx.clock.local(i.start_at):%H:%M} {i.title}"  # type: ignore[arg-type]
            for i in found]



_WORD_RE = re.compile(r"[\wё]+")


def _words(text: str) -> list[str]:
    words = (w.replace("ё", "е") for w in _WORD_RE.findall(text.lower()))
    return [WORD_SYNONYMS.get(w) or w for w in words if len(w) >= 2]


def _same_word(a: str, b: str) -> bool:
    """One word in two forms: «лабу» and «лаба», «стате» and «статистика», «вычгему» and «вычгем»."""
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    common = len(os.path.commonprefix([a, b]))
    return common >= max(3, min(len(a), len(b)) - 2)


def _score(words: list[str], title: str) -> float:
    have = _words(title)
    hits = [w for w in words if any(_same_word(w, t) for t in have)]
    if not any(len(w) >= 3 for w in hits):
        return 0.0
    return len(hits) / len(words)


async def items_matched(ctx: AppContext, words: str) -> list[Item]:
    wanted = _words(words)
    if not wanted:
        return []
    now = ctx.clock.now()
    scored = []
    for item in await ctx.items.query(statuses=[ItemStatus.ACTIVE]):
        if item.type == ItemType.NOTE or item.meta.get("rrule") or item.topic in NO_LLM_ROLES:
            continue
        score = _score(wanted, item.title)
        if score >= DONE_SCORE:
            far = abs((item.start_at - now).total_seconds()) if item.start_at else float("inf")
            scored.append((-score, far, item.id or 0, item))
    return [item for *_, item in sorted(scored, key=lambda s: s[:3])]


def done_question(item: Item, line: str) -> str:
    """«Закрыть? …», or the stage step a study item takes on «Сделано»."""
    if item.stage in NEXT_STAGE and item.status == ItemStatus.ACTIVE:
        step = f"{STAGE_LABELS[Stage(item.stage)]} → {STAGE_LABELS[Stage(NEXT_STAGE[item.stage])]}"
        return f"<b>Отметить стадию?</b> {line} · {step}"
    return f"<b>Закрыть?</b> {line}"


async def _close(ctx: AppContext, item_id: int) -> str:
    from planner.services.bus import LinesClosed

    item = await ctx.items.get(item_id)
    if item is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>"
    saved = await ctx.actions.done(item_id, expected_stage=item.stage or "")
    if saved.status == ItemStatus.DONE:
        await ctx.bus.publish(LinesClosed(saved.topic, [(saved, True)]))
        return "✅ <i>закрыл</i>"
    return f"✅ <i>стадия: {STAGE_LABELS[Stage(saved.stage)]}</i>" if saved.stage else "✅"
