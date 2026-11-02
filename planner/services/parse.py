"""Segments -> item drafts via the paid LLM (structured output), with code-side date validation."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from planner.llm.base import BudgetExceeded, LLMError, PoolExhausted
from planner.models import IncomingMessage, Item, ItemStatus, ItemType, Stage
from planner.text.dates import (
    WEEKDAY_SHORT,
    calendar_table,
    has_explicit_date,
    normalize_times,
    strip_trailing_time,
    plan_day_date,
    roll_forward_if_past,
)
from planner.text.glossary import glossary_prompt
from planner.text.repeat import parse_repeat, strip_repeat
from planner.text.segment import Segment
from planner.topics import NO_LLM_ROLES, NOTE_ROLES, PLAN_ROLES

if TYPE_CHECKING:
    from planner.clock import Clock
    from planner.llm.base import LLM
    from planner.repo.small import GlossaryRepo
    from planner.repo.settings import KVSettings

log = logging.getLogger(__name__)

_NULLABLE_STR = {"anyOf": [{"type": "string"}, {"type": "null"}]}

PARSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "segment": {"type": "integer"},
                    "type": {"type": "string", "enum": ["event", "deadline", "task", "note"]},
                    "title": {"type": "string"},
                    "date": _NULLABLE_STR,
                    "start_time": _NULLABLE_STR,
                    "end_date": _NULLABLE_STR,
                    "end_time": _NULLABLE_STR,
                    "topic_guess": {"type": "string"},
                    "subject": _NULLABLE_STR,
                    "stage": {"anyOf": [{"type": "string", "enum": ["do", "defend", "upload"]}, {"type": "null"}]},
                    "confidence": {"type": "number"},
                },
                "required": [
                    "segment", "type", "title", "date", "start_time", "end_date", "end_time",
                    "topic_guess", "subject", "stage", "confidence",
                ],
                "additionalProperties": False,
            },
        },
        "skipped": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["items", "skipped"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """Ты разбираешь сообщения из личного планера в Telegram. Пользователь пишет коротко, \
сокращениями, списками; одно сообщение часто содержит несколько дел. Код уже разрезал сообщение на \
пронумерованные сегменты. Для каждого сегмента из списка «Разбери сегменты» верни пункты планера \
или укажи номер сегмента в skipped.

Типы:
…
…
- task — дело без жёсткого срока, иногда с днём, когда его сделать (купить, позвонить, рега, залить);
- note — мысль, идея или информация без действия.

Поля:
- segment: номер сегмента;
- title: текст сегмента словами пользователя, только без даты и времени. Не перефразируй, не исправляй и
  не расшифровывай сокращения («стату деф» остаётся «стату деф»);
- date: дата в формате YYYY-MM-DD или null, если дата не названа и не следует из контекста;
- start_time, end_time: HH:MM или null; end_date: YYYY-MM-DD или null;
- topic_guess: одна из ролей summary, itmo, gym, work, it, fam, me или роль текущего топика;
- subject: полное название учебного предмета по словарю сокращений (для учёбы), иначе null;
- stage: для учебных задач стадия «сделать» = do, «задефать/защитить» = defend, «залить/загрузить» = upload, иначе null;
- confidence: от 0 до 1, насколько ты уверен в типе и дате.

Правила дат:
- относительные даты («завтра», «в среду», «на этой неделе») считай от даты сообщения;
- дата без года означает ближайшую будущую такую дату;
- для сегментов с пометкой [день плана: …] используй эту дату, если в самом сегменте нет другой явной даты;
- день недели определяй только по таблице «Календарь», не вычисляй сам;
- если в сегменте нет даты и её нельзя вывести, date = null.

…
пунктов, только если в нём явно несколько дел с разными сроками."""

_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


_WORD_RE = re.compile(r"\w+")
_TRAINING_WORDS = {"тренировка", "тренировки", "трен", "трень", "зал", "качалка", "gym"}


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower().replace("ё", "е"))


def user_words_title(title: str, segment_text: str) -> str:
    words = _words(title)
    source = set(_words(segment_text))
    if not words or any(w not in source for w in words):
        return segment_text
    return title.strip()


def is_training(title: str) -> bool:
    words = _words(title)
    return bool(words) and (words[0] in _TRAINING_WORDS or words[0].startswith("тренир"))


_WHEN_RE = re.compile(
    r"\b\d{1,2}[:.]\d{2}\b|(?<![а-яё])(?:сегодня|завтра|послезавтра|пн|вт|ср|чт|пт|сб|вс|понедельник\w*|вторник\w*|"
    r"сред[аеуы]|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*|до\s+(?:\d{1,2}|конца)|дедлайн\w*|собес\w*|"
    r"созвон\w*)(?![а-яё])",
    re.IGNORECASE,
)


_DAY_WORD_RE = re.compile(
    r"(?<![а-яё])(?:сегодня|завтра|послезавтра|пн|вт|ср|чт|пт|сб|вс|понедельник\w*|вторник\w*|сред[аеуы]|"
    r"четверг\w*|пятниц\w*|суббот\w*|воскресень\w*)(?![а-яё])", re.IGNORECASE)


def names_day(text: str) -> bool:
    return has_explicit_date(text) or bool(_DAY_WORD_RE.search(text))


def mentions_when(text: str) -> bool:
    """A date, a time or a day word: worth a model call even in a notes topic."""
    return has_explicit_date(text) or bool(_WHEN_RE.search(text))


_SPOKEN_RE = re.compile(r"(?<![\d.:])(\d{1,2})(?:[:.](\d{2}))?\s*(?:ч\w*\s+)?(утра|дня|вечера|ночи)\b", re.I)
_NOON = {"полдень": time(12), "полдня": time(12), "полночь": time(0)}


def _spoken(m: re.Match[str]) -> time | None:
    """«7 вечера» → 19:00, «3 дня» → 15:00, «12 ночи» → 0:00."""
    hour, minute, part = int(m[1]), int(m[2] or 0), m[3].lower()
    if part in ("дня", "вечера") and hour < 12:
        hour += 12
    elif part in ("ночи", "утра") and hour == 12:
        hour = 0
    return time(hour, minute) if hour < 24 and minute < 60 else None


def _names_time(text: str, t: time) -> bool:
    """«15:00», «15.00», «15 00», «в 15», «3 дня», «в полдень» or «сейчас» for 15:00 in the text itself."""
    low = text.lower()
    if re.search(r"\bсейчас\b", low) or any(word in low and t == at for word, at in _NOON.items()):
        return True
    if any(_spoken(m) == t for m in _SPOKEN_RE.finditer(low)):
        return True
    text = normalize_times(text)
    hours = {str(t.hour), f"{t.hour:02d}"}
    if any(f"{h}{sep}{t.minute:02d}" in text for h in hours for sep in ":."):
        return True
    return t.minute == 0 and re.search(
        rf"(?<![\w.:])(?:(?:в|к|с|до)\s+0?{t.hour}(?![\d.:])|0?{t.hour}\s*ч(?![а-яё]))", text, re.I) is not None


@dataclass
class Draft:
    segment: Segment
    item: Item
    confidence: float


@dataclass
class ParseResult:
    drafts: list[Draft]
    fallback: str | None = None  # "budget", "pools" or "error" when the LLM was not used


def _parse_date(value: Any) -> date | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _parse_time(value: Any) -> time | None:
    if not value or not isinstance(value, str):
        return None
    m = _HHMM_RE.match(value.strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return None
    return time(int(m[1]), int(m[2]))


class Parser:
    def __init__(self, *, llm: LLM, glossary: GlossaryRepo, clock: Clock, kv: KVSettings | None = None) -> None:
        self.llm = llm
        self.glossary = glossary
        self.clock = clock
        self.kv = kv

    @property
    def training_time(self) -> time:
        value = self.kv.seen.get("training_time") if self.kv is not None else None
        return _parse_time(value) or time(19, 0)

    def build_content(self, msg: IncomingMessage, segments: list[Segment], targets: list[Segment],
                      glossary: dict[str, str]) -> str:
        local = self.clock.local(msg.when)
        written = self.clock.local(msg.date).date()
        week_start = min(local.date(), written) - timedelta(days=min(local.date(), written).weekday())
        lines = [
            f"Дата и время сообщения: {local:%Y-%m-%d %H:%M}, {WEEKDAY_SHORT[local.weekday()]}. "
            "Часовой пояс Europe/Moscow.",
            f"Топик: {msg.topic or 'general'}",
        ]
        if msg.edited_date is not None:
            lines.append(f"Это правка сообщения, написанного {written:%Y-%m-%d}; дни плана считаются от этой даты.")
        if msg.forward_from:
            lines.append(f"Переслано от: {msg.forward_from}")
        lines += ["", "Календарь:", calendar_table(week_start, 35), "", "Словарь сокращений:",
                  glossary_prompt(glossary) or "(пусто)", "", "Сегменты сообщения:"]
        for seg in segments:
            marks = ""
            if seg.day is not None:
                d = plan_day_date(seg.day, written)
                marks += f" [день плана: {WEEKDAY_SHORT[d.weekday()]} {d:%d.%m.%Y}]"
            if seg.heading:
                marks += " [заголовок]"
            if seg.struck:
                marks += " [зачёркнуто]"
            lines.append(f"[{seg.idx}] {normalize_times(seg.text)}{marks}")
        lines += ["", "Разбери сегменты: " + ", ".join(str(s.idx) for s in targets)]
        return "\n".join(lines)

    async def parse(self, msg: IncomingMessage, segments: list[Segment], targets: list[Segment]) -> ParseResult:
        # Headings stay in the prompt as context but are never items: alone they are not worth a paid call.
        targets = [s for s in targets if not s.struck and not s.heading]
        if not targets or msg.topic in NO_LLM_ROLES:  # docs content never reaches an LLM, whoever calls
            return ParseResult([])
        if msg.topic in NOTE_ROLES and not any(mentions_when(s.text) for s in targets):
            return ParseResult(self.note_drafts(msg, targets))
        if self.kv is not None:
            await self.kv.get("training_time")  # refreshes kv.seen
        glossary = await self.glossary.all()
        try:
            data = await self.llm.complete(
                "parse", PARSE_SCHEMA, "text",
                system=SYSTEM_PROMPT,
                content=self.build_content(msg, segments, targets, glossary),
                effort="low",
            )
        except BudgetExceeded:
            return ParseResult(self.fallback_drafts(msg, targets), fallback="budget")
        except PoolExhausted:
            return ParseResult(self.fallback_drafts(msg, targets), fallback="pools")
        except LLMError as exc:
            log.warning("parse failed: %s", type(exc).__name__)
            return ParseResult(self.fallback_drafts(msg, targets), fallback="error")
        # A malformed output shape is handled in to_drafts; our own bugs are not caught here.
        drafts = self.to_drafts(data, msg, targets)
        raw_skipped = data.get("skipped")
        skipped = {i for i in raw_skipped if isinstance(i, int)} if isinstance(raw_skipped, list) else set()
        # A line the model silently dropped (neither an item nor skipped) still gets a plain card.
        covered = {d.segment.idx for d in drafts} | skipped
        missing = [s for s in targets if s.idx not in covered]
        if msg.topic in NOTE_ROLES:  # a note the model skipped is still his note: never lost («бот» news into it)
            drafts += self.note_drafts(msg, [s for s in targets if s.idx in skipped
                                             and s.idx not in {d.segment.idx for d in drafts}])
        return ParseResult(drafts + self.fallback_drafts(msg, missing))

    def _base_item(self, msg: IncomingMessage, seg: Segment) -> Item:
        meta: dict[str, Any] = {}
        if msg.forward_from:
            meta["forward_from"] = msg.forward_from
        return Item(
            type=ItemType.TASK, title=seg.text[:200], status=ItemStatus.PROPOSED, topic=msg.topic,
            source_chat_id=msg.chat_id, source_msg_id=msg.msg_id, source_thread_id=msg.thread_id,
            source_line_hash=seg.hash, meta=meta,
        )

    def _plan_date(self, msg: IncomingMessage, seg: Segment) -> date | None:
        if seg.day is None:
            return None
        # The plan week is fixed by when the plan was written, not by later edits.
        return plan_day_date(seg.day, self.clock.local(msg.date).date())

    def note_drafts(self, msg: IncomingMessage, targets: list[Segment]) -> list[Draft]:
        drafts = []
        for seg in targets:
            item = self._base_item(msg, seg)
            item.type = ItemType.NOTE
            item.meta["confidence"] = 1.0
            drafts.append(Draft(seg, item, 1.0))
        return drafts

    def apply_repeat(self, msg: IncomingMessage, seg: Segment, item: Item, start_t: time | None = None,
                     end_t: time | None = None) -> None:
        """«каждую сб ...»: the item becomes a series starting at its first occurrence (meta.rrule)."""
        rep = parse_repeat(seg.text)
        if rep is None or seg.day is not None:  # a day header of the weekly plan is not a routine
            return
        msg_day = self.clock.local(msg.when).date()
        base = item.start_at.astimezone(self.clock.tz).date() if item.start_at else msg_day
        first = rep.first_on_or_after(max(base, msg_day))
        item.start_at = datetime.combine(first, start_t or time(), tzinfo=self.clock.tz)
        item.all_day = start_t is None
        item.end_at = datetime.combine(first, end_t, tzinfo=self.clock.tz) if start_t and end_t and end_t > start_t \
            else None
        if item.type == ItemType.NOTE:
            item.type = ItemType.TASK
        item.meta.update(rrule=rep.rrule(first), routine=True)
        item.title = strip_repeat(item.title)[:200]

    def fallback_drafts(self, msg: IncomingMessage, targets: list[Segment]) -> list[Draft]:
        """Without the LLM every segment becomes a plain task card the user can date with buttons."""
        drafts = []
        for seg in targets:
            if seg.heading:
                continue
            item = self._base_item(msg, seg)
            plan = self._plan_date(msg, seg)
            if plan is not None:
                item.start_at = datetime.combine(plan, time(), tzinfo=self.clock.tz)
                item.all_day = True
            item.meta["confidence"] = 0.0
            item.meta["fallback"] = self.clock.today().isoformat()  # parsed again on a later edit, once a day
            self.apply_repeat(msg, seg, item)
            self._training_defaults(msg, item)
            drafts.append(Draft(seg, item, 0.0))
        return drafts

    def _training_defaults(self, msg: IncomingMessage, item: Item) -> None:
        if not is_training(item.title) or item.start_at is None or not item.all_day:
            return
        item.start_at = datetime.combine(item.start_at.date(), self.training_time, tzinfo=self.clock.tz)
        item.end_at = item.start_at + timedelta(minutes=90)
        item.all_day = False
        item.type = ItemType.EVENT
        if msg.topic in (None, "general", "summary"):
            item.topic = "gym"

    def to_drafts(self, data: dict[str, Any], msg: IncomingMessage, targets: list[Segment]) -> list[Draft]:
        by_idx = {s.idx: s for s in targets}
        sent = self.clock.local(msg.when)
        msg_day = sent.date()
        drafts: list[Draft] = []
        seen: set[tuple[Any, ...]] = set()  # the same item twice from one segment: the model repeating itself
        noted: set[int] = set()  # notes-topic segments already kept as one note
        raws = data.get("items")
        for raw in raws if isinstance(raws, list) else []:
            if not isinstance(raw, dict) or not isinstance(raw.get("segment"), int):
                continue  # malformed output: the line falls back to a plain card
            seg = by_idx.get(raw["segment"])
            if seg is None or seg.heading:  # «сделать:», «эта неделя»: context for the lines below, never an item
                continue
            notes = msg.topic in NOTE_ROLES and seg.day is None
            if notes and not mentions_when(seg.text):
                # A pasted letter or an idea names no day: one note as written, whatever the model made of it.
                drafts += self._one_note(msg, seg, noted)
                continue
            item = self._base_item(msg, seg)
            try:
                item.type = ItemType(raw.get("type"))
            except ValueError:
                item.type = ItemType.TASK
            item.title = user_words_title(str(raw.get("title") or ""), seg.text)[:200]

            day = _parse_date(raw.get("date"))
            plan = self._plan_date(msg, seg)
            if plan is not None and (day is None or not has_explicit_date(seg.text)):
                day = plan
            if day is not None and plan is None:
                if (msg_day - day).days > 7 and not has_explicit_date(seg.text):
                    day = None
                else:
                    day = roll_forward_if_past(day, msg_day, seg.text)
            start_t = _parse_time(raw.get("start_time"))
            if (start_t is not None and start_t == sent.time().replace(second=0, microsecond=0)
                    and not _names_time(seg.text, start_t)):
                start_t = None
            if notes and day == msg_day and start_t is None and not names_day(seg.text):
                day = None
            end_t = _parse_time(raw.get("end_time"))
            end_day = _parse_date(raw.get("end_date"))
            if day is not None:
                item.all_day = start_t is None
                item.start_at = datetime.combine(day, start_t or time(), tzinfo=self.clock.tz)
                if end_t is not None or end_day is not None:
                    end = datetime.combine(end_day or day, end_t or time(), tzinfo=self.clock.tz)
                    if end > item.start_at or (item.all_day and end_day and end_day >= day):
                        item.end_at = end

            guess = str(raw.get("topic_guess") or "").strip().lower()
            if guess in PLAN_ROLES and msg.topic in (None, "general", "summary"):  # never docs, reminds or a chat
                item.topic = guess
            subject = str(raw.get("subject") or "").strip()
            item.subject = subject[:100] if subject.lower() not in ("", "null", "none") else None
            stage = raw.get("stage")
            item.stage = stage if isinstance(stage, str) and stage in {s.value for s in Stage} else None
            try:
                confidence = max(0.0, min(1.0, float(raw.get("confidence", 0.5))))
            except (TypeError, ValueError):
                confidence = 0.5
            item.meta["confidence"] = round(confidence, 2)
            if start_t is not None and item.start_at is not None:
                item.title = strip_trailing_time(item.title)
            self.apply_repeat(msg, seg, item, start_t, end_t)
            self._training_defaults(msg, item)
            if notes and item.start_at is None:
                drafts += self._one_note(msg, seg, noted)  # undated in it/work/me: the text itself, once
                continue
            key = (seg.idx, item.title.casefold(), item.type, item.start_at, item.end_at)
            if key not in seen:
                seen.add(key)
                drafts.append(Draft(seg, item, confidence))
        return drafts

    def _one_note(self, msg: IncomingMessage, seg: Segment, noted: set[int]) -> list[Draft]:
        if seg.idx in noted:
            return []
        noted.add(seg.idx)
        return self.note_drafts(msg, [seg])
