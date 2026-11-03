
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.models import STAGE_LABELS, Item, ItemStatus, ItemType, Stage
from planner.settings import validate_setting
from planner.services import capture
from planner.services.actions import NEXT_STAGE
from planner.text.dates import WEEKDAY_SHORT, fmt_day, parse_date_input
from planner.text.ru import clip
from planner.text.study import is_myitmo, link_label
from planner.topics import ALIASES, NO_LLM_ROLES, PLAN_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

KINDS = ("hide_lessons", "remember", "setting", "done", "move", "skip")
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
WEEKDAY_SYNONYMS = {
    "пон": "пн", "понедельник": "пн", "вто": "вт", "вторник": "вт", "сре": "ср", "среда": "ср", "среду": "ср",
    "чет": "чт", "четверг": "чт", "пят": "пт", "пятница": "пт", "пятницу": "пт", "суб": "сб", "субб": "сб",
    "суббота": "сб", "субботу": "сб", "субботам": "сб", "вос": "вс", "воскресенье": "вс", "воскресеньям": "вс",
}
WORD_SYNONYMS = {"питон": "python", "питону": "python", "пайтон": "python",
                 "лабы": "лаба", "лабораторная": "лаба", "лабораторные": "лаба", "лаб": "лаба", "лекции": "лекция",
                 "практики": "практика", "практику": "практика"}
DONE_SCORE = 0.5
# «в itmo», «это учёба», «без дедлайна»: a topic named after a marker (or alone), in any of its forms
UNDATED_RE = re.compile(r"\bбез\s+(?:даты|дедлайна|срока|дня)\b")
TOPIC_STEMS = {"учеб": "itmo", "итмо": "itmo", "универ": "itmo", "вуз": "itmo", "работ": "work", "зал": "gym",
               "спорт": "gym", "семья": "fam", "семью": "fam", "семье": "fam", "семейн": "fam"}  # «в семь»: a time
TOPIC_MARKERS = ("в", "во", "на", "это", "по")
MOVE_WORDS = 12  # a longer reply is a question for the model
URL_RE = re.compile(r"https?://[^\s<>«»\"']+")
ARROW_RE = re.compile(r"\s*(?:->|→|=>|—>)\s*")


def prompt_part() -> str:
    keys = "; ".join(f"{k} — {v}" for k, v in SETTINGS_ALLOWED.items())
    return f"""…





{keys}…




{", ".join(PLAN_ROLES)}…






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
        if not rule or len(rule) > 80 or all(w in WEEKDAY_SHORT for w in rule.split()):
            return None
        return Proposed(kind, rule)
    if kind == "remember":
        return Proposed(kind, arg[:300]) if arg else None
    if kind == "done":  # the words of a title; reply() swaps them for the id of the item they match
        return Proposed(kind, arg[:120]) if _words(arg) else None
    if kind == "move":
        head, sep, words = arg.partition(":")
        topic = next((r for w in _WORD_RE.findall(head.lower()) if (r := _role(w))), None)
        undated = bool(UNDATED_RE.search(head.lower()))
        if not sep or not (topic or undated) or not _words(words):
            return None
        return Proposed(kind, f"{topic or '-'} {int(undated)} {words.strip()[:120]}")
    if kind == "skip":  # «тренировка: пт -> чт»: the day, the new day or «-», the words; reply() finds the item
        words, sep, days = arg.rpartition(":")
        said = [_day_word(d) for d in ARROW_RE.split(days.strip(), maxsplit=1)]
        if not sep or not _words(words) or not all(said):
            return None
        return Proposed(kind, f"{said[0]} {said[1] if len(said) > 1 else '-'} {words.strip()[:120]}")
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
    if p.kind == "class_link":
        url, _, key = p.arg.partition(" ")
        return f"ссылка для «{escape(key)}»: {link_label(url)} {escape(url)} вместо ссылки из my.itmo"
    if p.kind == "move":
        topic, undated, _ = _move_arg(p.arg)
        return f"перенести: {where(topic, undated)}"
    if p.kind == "skip":
        _, day, new = p.arg.split(" ")
        old_day = fmt_day(date.fromisoformat(day))
        return f"…{old_day}" if new == "-" else (
            f"…{old_day} → {fmt_day(date.fromisoformat(new))}")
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
    if p.kind == "move":
        topic, undated, item_id = _move_arg(p.arg)
        item = await ctx.items.get(int(item_id))
        if item is None or item.status != ItemStatus.ACTIVE:
            return "<i>уже закрыто</i>"
        await move(ctx, int(item_id), topic, undated)
        return f"✅ <i>перенёс: {escape(where(topic, undated))}</i>"
    if p.kind == "skip":
        return await _skip(ctx, p.arg)
    if p.kind == "hide_lessons":
        rules = [str(r) for r in await ctx.kv.get("myitmo_hide") or []]
        if p.arg not in rules:
            await ctx.kv.set("myitmo_hide", [*rules, p.arg])
        await _resync(ctx)
        return f"✅ <i>скрываю пары «{escape(p.arg)}» (список: /myitmo hide)</i>"
    if p.kind == "class_link":
        url, _, key = p.arg.partition(" ")
        links = dict(await ctx.kv.get("class_links") or {})
        await ctx.kv.set("class_links", validate_setting("class_links", {**links, key: url}))
        await _resync(ctx)
        return (f"✅ <i>ссылка для «{escape(key)}»: {link_label(url)} — в /day, утре и перед парой "
                "(список: /memory)</i>")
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


async def _resync(ctx: AppContext) -> None:
    """A my.itmo sync now, so a new rule (hidden classes, a class link) shows at once."""
    feature = next((f for f in ctx.features if f.name == "myitmo"), None)
    if feature is not None:
        try:
            await feature.sync_job(ctx)  # type: ignore[attr-defined]
        except Exception:  # the rule is saved; the next sync applies it anyway
            log.exception("sync after a new rule failed")


async def link_rule(ctx: AppContext, p: Proposed, message: str) -> Proposed | None:
    """«запомни» with a link and a class of his upcoming my.itmo lessons: the class_links rule for that class —
    «Общее языкознание (лекция)» when the kind is named too, the subject alone (every kind) when not. None: no
    link, or no class or more than one fits (then it stays a fact)."""
    found = URL_RE.findall(message)  # his own words only: a URL in the model's arg may be from anywhere
    if not found:
        return None
    url = found[0].rstrip(".,;:!?)")
    said = _words(URL_RE.sub(" ", f"{message} {p.arg}"))

    def named(text: str) -> bool:
        words = _words(text)
        return bool(words) and all(any(_same_word(w, s) for s in said) for w in words)

    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], start_from=ctx.clock.now())
    titles = {i.title for i in items if is_myitmo(i)}
    full = {t for t in titles if named(t)}
    subjects = {t.rsplit(" (", 1)[0] for t in titles if named(t.rsplit(" (", 1)[0])}  # «Матан (углубл.) (лекция)»
    key = next(iter(full)) if len(full) == 1 else next(iter(subjects)) if len(subjects) == 1 and not full else None
    return Proposed("class_link", f"{url} {key}") if key else None


async def facts_text(ctx: AppContext) -> str | None:
    facts = [f for f in await ctx.kv.get("memory_facts") or [] if isinstance(f, dict) and f.get("text")]
    links = dict(await ctx.kv.get("class_links") or {})
    lines = [f"- {f['text']} ({f.get('at', '')})" for f in facts]
    lines += [f"- ссылка на «{k}» — его {link_label(str(v))}, не из my.itmo (уже стоит в плане)"
              for k, v in links.items()]
    return "Он просил запомнить:\n" + "\n".join(lines) if lines else None


async def memory_command(ctx: AppContext, args: str) -> str:
    """/memory — what the bot remembers about him; /memory -2 — forget fact 2; /memory clear — forget all."""
    facts = list(await ctx.kv.get("memory_facts") or [])
    arg = args.strip()
    links = dict(await ctx.kv.get("class_links") or {})
    if arg == "clear":
        await ctx.kv.set("memory_facts", [])
        return "Забыл всё, что ты просил запомнить." + ("\nСсылки на пары остались: /settings class_links off"
                                                       if links else "")
    if arg.startswith("-") and arg[1:].isdigit() and 1 <= int(arg[1:]) <= len(facts):
        gone = facts.pop(int(arg[1:]) - 1)
        await ctx.kv.set("memory_facts", facts)
        return f"Забыл: «{escape(str(gone.get('text', '')))}»"
    if not facts and not links:
        return "Пока ничего не запоминал. Напиши в «бот», например: «запомни: зал теперь вт и чт»."
    parts = []
    if facts:
        lines = [f"{n}. {escape(str(f.get('text', '')))}" for n, f in enumerate(facts, 1)]
        parts.append("🧠 <b>Помню</b>\n" + "\n".join(lines)
                     + "\n<i>/memory -2 — забыть пункт, /memory clear — всё</i>")
    if links:
        lines = [f'• {escape(k)} — <a href="{escape(str(v), quote=True)}">{link_label(str(v))}</a>'
                 for k, v in links.items()]
        parts.append("🔗 <b>Ссылки на пары</b> (вместо my.itmo)\n" + "\n".join(lines)
                     + "\n<i>/settings class_links — править, /settings class_links off — убрать</i>")
    return "\n\n".join(parts)


async def lessons_matched(ctx: AppContext, rule: str) -> list[str]:
    """The upcoming my.itmo lessons a hide rule would catch, as «сб, 31 окт 15:30 Title» (empty: no title fits)."""
    from planner.models import ItemStatus
    from planner.text.dates import fmt_day
    from planner.text.study import hidden_by, is_myitmo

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



def _role(word: str) -> str | None:
    """The plan topic a word names: a role, an alias, or a form of «учёба», «работа», «зал», «семья»."""
    word = word.replace("ё", "е")
    role = ALIASES.get(word, word)
    if role in PLAN_ROLES:
        return role
    return next((r for stem, r in TOPIC_STEMS.items() if word.startswith(stem) and len(word) <= len(stem) + 2),
                None)


def move_asked(text: str) -> tuple[str | None, bool] | None:
    """A short reply that moves an item: (the topic or None, without a date), or None (not such a reply)."""
    low = text.lower().replace("ё", "е")
    words = _WORD_RE.findall(low)
    if not words or len(words) > MOVE_WORDS:
        return None
    undated = bool(UNDATED_RE.search(low))
    topic = next((r for prev, w in zip(["", *words], words, strict=False)
                  if (prev in TOPIC_MARKERS or len(words) == 1) and (r := _role(w))), None)
    return (topic, undated) if topic or undated else None


def where(topic: str | None, undated: bool) -> str:
    return ", ".join([*([f"в {topic}"] if topic else []), *(["без даты"] if undated else [])])


def _move_arg(arg: str) -> tuple[str | None, bool, str]:
    topic, undated, rest = arg.split(" ", 2)
    return (None if topic == "-" else topic), undated == "1", rest


def moves(item: Item, topic: str | None, undated: bool) -> bool:
    return bool(topic and topic != item.topic) or (undated and item.start_at is not None)


async def move(ctx: AppContext, item_id: int, topic: str | None, undated: bool) -> Item:
    saved = await ctx.actions.move(item_id, topic=topic, undated=undated)
    if topic:
        await capture.follow_move(ctx, saved)
    return saved


async def move_question(ctx: AppContext, p: Proposed) -> tuple[str, Proposed | None]:
    topic, undated, words = _move_arg(p.arg)
    found = await items_matched(ctx, words)
    if not found:
        return (f"Не нашёл в плане «{escape(words)}». Напиши, как дело названо в плане, или ответь на его "
                "…"), None
    item = found[0]
    title = capture.line(ctx, item, topic=False)
    if not moves(item, topic, undated):
        return f"Уже так: {title} · {escape(item.topic or '')}", None
    question = f"<b>Перенести?</b> {title} · {escape(item.topic or '')} → {escape(where(topic, undated))}"
    return question, Proposed("move", f"{topic or '-'} {int(undated)} {item.id}")


async def move_button(ctx: AppContext, item: Item, topic: str) -> InlineKeyboardButton:
    """«➡️ в itmo» under a receipt whose news matched an item of another topic: pressed, it moves it (no «Нет»)."""
    action_id = await ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, ?)",
                                     ("move", f"{topic} 0 {item.id}", ctx.clock.now().isoformat()))
    title = clip(item.title, 24, squash=True)
    return InlineKeyboardButton(text=f"➡️ «{title}» в {topic}", callback_data=f"ia:{action_id}:y")



_PROBE_DAY = date(2026, 1, 5)  # any day: normalize() only checks that the model's day is a day at all


def _day_word(text: str) -> str | None:
    """The model's day as one token parse_date_input reads («пятница» → «пт», «9 нояб» → «9_нояб»), or None."""
    words = [WEEKDAY_SYNONYMS.get(w, w) for w in text.lower().replace("ё", "е").split()]
    said = " ".join(w for w in words if w not in ("в", "во", "на"))
    return said.replace(" ", "_") if said and parse_date_input(said, _PROBE_DAY) is not None else None


def _day_of(word: str, today: date) -> date | None:
    return parse_date_input(word.replace("_", " "), today)


def _on(day: date) -> str:
    """«Во вт, 20 окт», «В пт, 23 окт»."""
    return f"{'Во' if day.weekday() == 1 else 'В'} {fmt_day(day)}"


async def routines_matched(ctx: AppContext, words: str) -> list[Item]:
    """The open routines (meta.rrule) the model's words name, best first."""
    wanted = _words(words)
    if not wanted:
        return []
    scored = []
    for item in await ctx.items.query(statuses=[ItemStatus.ACTIVE]):
        if not item.meta.get("rrule") or item.topic in NO_LLM_ROLES:
            continue
        score = _score(wanted, item.title)
        if score >= DONE_SCORE:
            scored.append((-score, item.id or 0, item))
    return [item for *_, item in sorted(scored, key=lambda s: s[:2])]


async def skip_question(ctx: AppContext, p: Proposed) -> tuple[str, Proposed | None]:
    """«Отменить? тренировка · пт, 23 окт, 19:00» or «Перенести? … → чт, 22 окт» for the routine the words name on
    that day, or what to say instead (no such routine, no occurrence that day)."""
    from planner.services.agenda import occurrence_starts

    day_word, new_word, words = p.arg.split(" ", 2)
    today = ctx.clock.today()
    day = _day_of(day_word, today)
    new = _day_of(new_word, today) if new_word != "-" else None
    found = await routines_matched(ctx, words)
    if day is None or not found:
        return f"Не нашёл повторяющегося «{escape(words)}» в плане. Напиши, как оно названо в плане.", None
    item = found[0]
    starts = occurrence_starts(ctx, item, day, day + timedelta(days=1))
    if not starts:
        return f"{_on(day)} «{escape(item.title)}» и так нет.", None
    title = f"{escape(clip(item.title, 60, squash=True))} · {fmt_day(day)}"
    if not item.all_day:
        title += f", {starts[0]:%H:%M}"
    if new is None:
        return f"<b>Отменить?</b> {title}", Proposed("skip", f"{item.id} {day.isoformat()} -")
    if new == day:
        return f"Уже так: {title}", None
    if occurrence_starts(ctx, item, new, new + timedelta(days=1)):  # a one-off there would be its twin
        return f"{_on(new)} «{escape(item.title)}» и так есть.", None
    return (f"<b>Перенести?</b> {title} → {fmt_day(new)}",
            Proposed("skip", f"{item.id} {day.isoformat()} {new.isoformat()}"))


async def _skip(ctx: AppContext, arg: str) -> str:
    """«Да»: the day leaves the series (meta.skip); a move adds a one-off on the new day at the same time. One
    journal group: /undo takes back both."""
    from planner.services.agenda import occurrence_starts

    item_id, day_iso, new_iso = arg.split(" ")
    item = await ctx.items.get(int(item_id))
    if item is None or item.status != ItemStatus.ACTIVE or not item.meta.get("rrule"):
        return "<i>уже закрыто</i>"
    day = date.fromisoformat(day_iso)
    starts = occurrence_starts(ctx, item, day, day + timedelta(days=1))
    if day_iso in (item.meta.get("skip") or []) or not starts:  # a second «Да» for that day
        return "<i>уже снято</i>"
    async with ctx.actions.group("skip", actor="user") as g:
        meta = {**item.meta, "skip": sorted({*(item.meta.get("skip") or []), day_iso})}
        await g.save(item, item.copy(meta=meta), "edit")
        if new_iso != "-":
            start = datetime.combine(date.fromisoformat(new_iso), starts[0].timetz())
            length = (item.end_at - item.start_at) if item.end_at and item.start_at else None
            await g.save(None, Item(
                type=item.type, title=item.title, topic=item.topic, status=ItemStatus.ACTIVE, subject=item.subject,
                start_at=start, end_at=start + length if length else None, all_day=item.all_day,
                meta={"moved_from": day_iso, "series": item.id}), "create")
    if new_iso == "-":
        return f"✅ <i>отменил: {fmt_day(day)}</i>"
    return f"✅ <i>перенёс: {fmt_day(day)} → {fmt_day(date.fromisoformat(new_iso))}</i>"
