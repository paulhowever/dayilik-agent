"""Segments -> item drafts via the paid LLM (structured output), with code-side date validation."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from planner import guards
from planner.llm.base import BudgetExceeded, LLMError, PoolExhausted
from planner.models import IncomingMessage, Item, ItemStatus, ItemType, Stage
from planner.text.dates import (
    WEEKDAY_SHORT,
    calendar_block,
    message_stamp,
    week_monday,
    normalize_times,
    strip_trailing_time,
    plan_day_date,
)
from planner.text.deeds import (
    _ASK_TASK_RE,
    _DD_RE,
    _droppable,
    _words,
    bare_when,
    is_remark,
    is_training,
    link_line,
    mentions_when,
    names_day,
    names_no_deed,
)
from planner.text import importance
from planner.text.glossary import glossary_prompt
from planner.text.repeat import is_interval_deed, parse_repeat, strip_repeat
from planner.text.segment import Segment
from planner.text.subjects import canonical, named_in, words_of
from planner.text.subjects import prompt_part as subjects_prompt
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
                    "importance": {"anyOf": [{"type": "string", "enum": ["high", "low"]}, {"type": "null"}]},
                    "confidence": {"type": "number"},
                },
                "required": [
                    "segment", "type", "title", "date", "start_time", "end_date", "end_time",
                    "topic_guess", "subject", "stage", "importance", "confidence",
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
- event — встреча или занятие в конкретное время или день (собес 15:00, пара, тренировка, поездка, кр, экзамен,
  зачёт, коллоквиум: их пишут в этот день, сдавать нечего);
- deadline — срок сдачи или крайний день (сдать до, дедлайн, «лаба до пт»);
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
- importance: high, только если в тексте прямо сказано, что дело важное или срочное; low — если сказано, что оно не \
горит; иначе null. По содержанию дела не выводи;
- confidence: от 0 до 1, насколько ты уверен в типе и дате.

Правила дат:
- относительные даты («завтра», «в среду», «на этой неделе») считай от даты сообщения;
- дата без года означает ближайшую будущую такую дату;
- для сегментов с пометкой [день плана: …] используй эту дату, если в самом сегменте нет другой явной даты;
- день недели определяй только по таблице «Календарь», не вычисляй сам;
- если в сегменте нет даты и её нельзя вывести, date = null.

Заголовки, ссылки без смысла и служебный текст клади в skipped. Строка из одного названия предмета \
(«вычгем» под «по экзам:») — тоже заголовок, а не пункт. Из одного сегмента делай несколько \
пунктов, только если в нём явно несколько дел с разными сроками."""

ROLES_SAID = "одна из ролей " + ", ".join(PLAN_ROLES)  # topic_guess in SYSTEM_PROMPT: the owner's forum topics


def system_prompt(roles: tuple[str, ...] = PLAN_ROLES) -> str:
    """SYSTEM_PROMPT with this person's plan topics for topic_guess (the owner's: the constant as it is)."""
    return SYSTEM_PROMPT.replace(ROLES_SAID, "одна из ролей " + ", ".join(roles), 1)


SUBJECTS_STATE = "state:subjects"  # his subjects and their words (services/subjects writes it after a my.itmo sync)
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


# Set while a message is kept as is because the caller has just heard the provider is out (services/assistant, a
# guest's chat): the parse goes straight to its fallback instead of a second call that fails the same way after the
# same timeout. The value is the fallback's reason, "pools" or "error".
MODEL_DOWN: ContextVar[str | None] = ContextVar("model_down", default=None)


@contextmanager
def model_down(reason: str) -> Iterator[None]:
    """Inside: parse() does not ask the model, it returns its fallback drafts with this reason."""
    token = MODEL_DOWN.set(reason)
    try:
        yield
    finally:
        MODEL_DOWN.reset(token)


def _worth_parsing(text: str) -> bool:
    """In a notes topic only a line that says when is a deed; a short «полить цветы раз в 2 недели» says it too."""
    return mentions_when(text) or is_interval_deed(text)


@dataclass
class Draft:
    segment: Segment
    item: Item
    confidence: float


@dataclass
class ParseResult:
    drafts: list[Draft]
    fallback: str | None = None  # "budget", "pools" or "error" when the LLM was not used
    skipped: list[str] = field(default_factory=list)  # lines the model says hold no deed, and nothing was made of


def _bare_subject(line: str, names: set[str]) -> bool:
    """«Линейная алгебра» over its lines: a name of a subject and nothing more is a heading."""
    said = " ".join(words_of(line))
    return any(said == " ".join(words_of(name)) for name in names)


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
    def __init__(self, *, llm: LLM, glossary: GlossaryRepo, clock: Clock, kv: KVSettings | None = None,
                 roles: Callable[[], Awaitable[tuple[str, ...]]] | None = None,
                 terms: Callable[[], Awaitable[tuple[dict[str, str], dict[str, list[str]]]]] | None = None) -> None:
        self.llm = llm
        self.glossary = glossary
        self.clock = clock
        self.kv = kv
        # The abbreviations and the subjects with their words (services/subjects.terms: a groupmate's are the
        # group's); None: the glossary and the subjects kept in kv, as they are.
        self.terms = terms
        # Another person's plan topics (ctx.plan_roles): the model's guess and a training's gym only among them, and
        # an undated note is kept as one (his chat has no note topics). None: the owner's forum (PLAN_ROLES).
        self.roles = roles
        # Another person's trainings get only an hour he set himself (a row of his, read in parse()): the default
        # 19:00 is the owner's default, not his. The owner's: always the setting, its default too.
        self._own_training = roles is None

    @property
    def training_time(self) -> time | None:
        """Read on every use: vision builds drafts without parse(), and /settings may have changed it. None: another
        person who set none — his training without a time stays without one."""
        if not self._own_training:
            return None
        value = self.kv.seen.get("training_time") if self.kv is not None else None
        return _parse_time(value) or time(19, 0)

    def build_content(self, msg: IncomingMessage, segments: list[Segment], targets: list[Segment],
                      glossary: dict[str, str], subjects: dict[str, list[str]] | None = None) -> str:
        local = self.clock.local(msg.when)
        written = self.clock.local(msg.date).date()
        week_start = week_monday(min(local.date(), written))
        lines = [
            message_stamp(local),
            f"Топик: {msg.topic or 'general'}",
        ]
        if msg.edited_date is not None:
            lines.append(f"Это правка сообщения, написанного {written:%Y-%m-%d}; дни плана считаются от этой даты.")
        if msg.forward_from:
            lines.append(f"Переслано от: {msg.forward_from}")
        lines += ["", *calendar_block(week_start), "", "Словарь сокращений:",
                  glossary_prompt(glossary) or "(пусто)", "",
                  *([subjects_prompt(subjects), ""] if subjects else []), "Сегменты сообщения:"]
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
        if msg.topic in NOTE_ROLES and not any(_worth_parsing(s.text) for s in targets):
            # Ideas (it, work, me) are kept as written, without a model call; «созвон в ср 15:00» still parses.
            return ParseResult(self.note_drafts(msg, targets))
        glossary, known = await self._terms()
        links: dict[int, str] = {}  # segment idx -> the link line right under it
        if msg.topic not in NOTE_ROLES:
            if is_remark([s.text for s in segments]):
                return ParseResult([])  # said to the bot, not written into the plan
            targets, links = self._deeds(segments, targets)
            if not targets:
                return ParseResult([])
        if self.kv is not None:
            await self.kv.get("training_time")  # refreshes kv.seen
            await self.kv.get("important_kinds")
            if self.roles is not None:
                self._own_training = await self.kv.has("training_time")
        roles = await self.roles() if self.roles is not None else PLAN_ROLES
        down = MODEL_DOWN.get()
        if down is not None:  # the provider was just heard to be out: the same failing call is not made again
            return ParseResult(self.fallback_drafts(msg, targets, roles=roles), fallback=down)
        try:
            data = await self.llm.complete(
                "parse", PARSE_SCHEMA, "text",
                system=system_prompt(roles),
                content=self.build_content(msg, segments, targets, glossary, known),
                effort="low",
            )
        except BudgetExceeded:
            return ParseResult(self.fallback_drafts(msg, targets, roles=roles), fallback="budget")
        except PoolExhausted:
            return ParseResult(self.fallback_drafts(msg, targets, roles=roles), fallback="pools")
        except LLMError as exc:
            log.warning("parse failed: %s", type(exc).__name__)
            return ParseResult(self.fallback_drafts(msg, targets, roles=roles), fallback="error")
        # A malformed output shape is handled in to_drafts; our own bugs are not caught here.
        drafts = self.to_drafts(data, msg, targets, roles=roles)
        if known:
            self._his_subjects(drafts, known, glossary)
        raw_skipped = data.get("skipped")
        skipped = {i for i in raw_skipped if isinstance(i, int)} if isinstance(raw_skipped, list) else set()
        # A line the model silently dropped (neither an item nor skipped) still gets a plain card.
        covered = {d.segment.idx for d in drafts} | skipped
        missing = [s for s in targets if guards.lost_line(s.idx, covered)]
        if msg.topic in NOTE_ROLES:  # a note the model skipped is still his note: never lost («бот» news into it)
            drafts += self.note_drafts(msg, [s for s in targets if s.idx in skipped
                                             and s.idx not in {d.segment.idx for d in drafts}])
        drafts += self.fallback_drafts(msg, missing, roles=roles)
        for idx, url in links.items():
            for d in drafts:
                if d.segment.idx == idx:
                    d.item.meta.setdefault("url", url)
        made = {d.segment.idx for d in drafts}
        names = {*known, *glossary, *glossary.values()}
        last = max(made, default=-1)
        return ParseResult(drafts, skipped=[
            s.text for s in targets if s.idx in skipped and s.idx not in made
            and not names_no_deed(s.text, over_lines=s.idx < last) and not _bare_subject(s.text, names)])

    async def _terms(self) -> tuple[dict[str, str], dict[str, list[str]]]:
        if self.terms is not None:
            return await self.terms()
        got = await self.kv.get(SUBJECTS_STATE) if self.kv is not None else None
        known = {str(k): [str(w) for w in v] for k, v in got.items()} if isinstance(got, dict) else {}
        return await self.glossary.all(), known

    @staticmethod
    def _his_subjects(drafts: list[Draft], known: dict[str, list[str]], glossary: dict[str, str]) -> None:
        """A subject only from his list (a name of the model's own → the subject its words name, or none); a study item
        without one gets the subject its line names, by code."""
        names = list(known)
        for d in drafts:
            subject = canonical(d.item.subject, names, known) if d.item.subject else None
            if subject is None and d.item.topic == "itmo":
                subject = named_in(d.segment.text, names, glossary, known)
            d.item.subject = subject

    @staticmethod
    def _deeds(segments: list[Segment], targets: list[Segment]) -> tuple[list[Segment], dict[int, str]]:
        """The targets that can be deeds, and the links that belong to the line above them. A time or a date
        alone and a labelled link under a line are not."""
        by_idx = {s.idx: s for s in segments}
        kept, links = [], {}
        for seg in targets:
            if seg.day is None and bare_when(seg.text):
                continue
            url = link_line(seg.text)
            above = by_idx.get(seg.idx - 1)
            if url is not None and above is not None and not above.heading and not link_line(above.text):
                links[above.idx] = url
                continue
            kept.append(seg)
        return kept, links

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
        if base <= msg_day and not names_day(seg.text):  # no day said: the model's «today» is not one
            first = rep.skips_today(msg_day)
        item.start_at = datetime.combine(first, start_t or time(), tzinfo=self.clock.tz)
        item.all_day = start_t is None
        item.end_at = datetime.combine(first, end_t, tzinfo=self.clock.tz) if start_t and end_t and end_t > start_t \
            else None
        if item.type == ItemType.NOTE:
            item.type = ItemType.TASK
        item.meta.update(rrule=rep.rrule(first), routine=True)
        item.title = strip_repeat(item.title, rep)[:200]

    def fallback_drafts(self, msg: IncomingMessage, targets: list[Segment], *,
                        roles: tuple[str, ...] = PLAN_ROLES) -> list[Draft]:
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
            self._training_defaults(msg, item, roles)
            drafts.append(Draft(seg, item, 0.0))
        self._importance(drafts)
        return drafts

    def _training_defaults(self, msg: IncomingMessage, item: Item, roles: tuple[str, ...] = PLAN_ROLES) -> None:
        """A training without a time is at the usual hour (setting training_time, 19:00) for 1.5 h, in gym when he
        has that topic. Another person with no hour of his own: it stays as he said it."""
        at = self.training_time
        if at is None or not is_training(item.title) or item.start_at is None or not item.all_day:
            return
        item.start_at = datetime.combine(item.start_at.date(), at, tzinfo=self.clock.tz)
        item.end_at = item.start_at + timedelta(minutes=90)
        item.all_day = False
        item.type = ItemType.EVENT
        if msg.topic in (None, "general", "summary") and "gym" in roles:
            item.topic = "gym"

    def to_drafts(self, data: dict[str, Any], msg: IncomingMessage, targets: list[Segment], *,
                  roles: tuple[str, ...] = PLAN_ROLES) -> list[Draft]:
        """The model's items as drafts; roles: the topics his lines may go to (ctx.plan_roles)."""
        by_idx = {s.idx: s for s in targets}
        sent = self.clock.local(msg.when)
        msg_day = sent.date()
        drafts: list[Draft] = []
        seen: set[tuple[Any, ...]] = set()  # the same item twice from one segment: the model repeating itself
        noted: set[int] = set()  # notes-topic segments already kept as one note
        titled: set[int] = set()  # segments whose first item is made
        raws = data.get("items")
        for raw in raws if isinstance(raws, list) else []:
            if not isinstance(raw, dict) or not isinstance(raw.get("segment"), int):
                continue  # malformed output: the line falls back to a plain card
            seg = by_idx.get(raw["segment"])
            if seg is None or seg.heading:  # «сделать:», «эта неделя»: context for the lines below, never an item
                continue
            notes = msg.topic in NOTE_ROLES and seg.day is None
            if notes and not _worth_parsing(seg.text):
                # A pasted letter or an idea names no day: one note as written, whatever the model made of it.
                drafts += self._one_note(msg, seg, noted)
                continue
            item = self._base_item(msg, seg)
            try:
                item.type = ItemType(raw.get("type"))
            except ValueError:
                item.type = ItemType.TASK
            title = str(raw.get("title") or "").strip()
            item.title = guards.title_in_his_words(title, seg.text, first=seg.idx not in titled)[:200]
            titled.add(seg.idx)

            plan = self._plan_date(msg, seg)
            day = guards.header_day(_parse_date(raw.get("date")), plan, seg.text)
            start_t = guards.sending_time(_parse_time(raw.get("start_time")),
                                          sent.time().replace(second=0, microsecond=0), seg.text)
            if plan is None:
                day = guards.writing_day(day, msg_day, seg.text)
                day = guards.last_year(day, msg_day, seg.text)
                day = guards.unnamed_today(day, msg_day, start_t, seg.text)
                day = guards.week_is_no_day(day, start_t, seg.text)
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
            if guess in roles and msg.topic in (None, "general", "summary"):  # never docs, reminds or a chat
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
            if raw.get("importance") in (importance.HIGH, importance.LOW):
                item.meta[importance.KEY] = raw["importance"]  # the model's word: only when the code found none
            if start_t is not None and item.start_at is not None:
                item.title = strip_trailing_time(item.title)
            self.apply_repeat(msg, seg, item, start_t, end_t)
            self._training_defaults(msg, item, roles)
            if notes and item.start_at is None:
                drafts += self._one_note(msg, seg, noted)  # undated in it/work/me: the text itself, once
                continue
            if msg.topic not in NOTE_ROLES:
                item.type = guards.type_he_said(item.type, seg.text, item.title, dated=item.start_at is not None,
                                                timed=start_t is not None,
                                                notes=self.roles is not None)
            if item.topic == "itmo" or item.subject:
                item.title = guards.raw_deadline(item.title, seg.text)
            key = (seg.idx, item.title.casefold(), item.start_at, item.end_at)
            if not guards.item_twice(key, seen):
                seen.add(key)
                drafts.append(Draft(seg, item, confidence))
        self._importance(drafts)
        return self._drop_pieces(drafts)

    def _importance(self, drafts: list[Draft]) -> None:
        """The level by code: the word of the line, else of its section heading
        («срочно:» in a pinned plan), else the model's, else the kind (an exam) while important_kinds keeps it; the
        word leaves the title. A note has no level."""
        kinds = self.kv.seen.get("important_kinds") if self.kv is not None else None  # not read yet: all kinds
        for d in drafts:
            item, seg = d.item, d.segment
            if item.type == ItemType.NOTE:
                item.meta.pop(importance.KEY, None)
                continue
            level = importance.split(seg.text)[0]
            if level is None and seg.context and seg.day is None:
                level = importance.split(seg.context)[0]
            level = level or item.meta.get(importance.KEY) or importance.of_kind(seg.text, kinds)
            word, title = importance.split(item.title)
            if word is not None and title:
                item.title = title
            if level is None:
                item.meta.pop(importance.KEY, None)
            else:
                item.meta[importance.KEY] = level

    @staticmethod
    def _drop_pieces(drafts: list[Draft]) -> list[Draft]:
        """«закинь таску, почитать теорию + тесты» is one deed: «+ тесты», «закинь таску» are not cards of their own."""
        per_seg: dict[int, int] = {}
        for d in drafts:
            per_seg[d.segment.idx] = per_seg.get(d.segment.idx, 0) + 1
        kept: list[Draft] = []
        for d in drafts:
            if not guards.piece_of_a_deed(d.item.title, d.segment.text, per_seg[d.segment.idx] > 1):
                kept.append(d)
                continue
            main = next((k for k in kept if k.segment.idx == d.segment.idx), None)
            term = bool(_DD_RE.search(d.item.title))  # «дд завтра»: the line's term, never words of its deed
            if main is not None and term and d.item.start_at is not None and main.item.start_at is None:
                Parser._takes_term(main, d)
            elif main is not None and not term and not _ASK_TASK_RE.search(d.item.title) and _words(d.item.title):
                # «+ тесты» is part of the deed: it stays in its title, not in a card of its own
                add = d.item.title.strip().lstrip("+ ")
                if add.lower() not in main.item.title.lower():
                    main.item.title = f"{main.item.title} + {add}"[:200]
        # every piece of a line can't go: the line keeps its first card then
        lost = {d.segment.idx for d in drafts} - {d.segment.idx for d in kept}
        return kept + [next(d for d in drafts if d.segment.idx == i) for i in sorted(lost)]

    @staticmethod
    def _takes_term(main: Draft, piece: Draft) -> None:
        """«отменить бронь, дд завтра вечером» cut as an undated deed (or the whole line as a note) and «дд» on a day:
        the day is the deed's term, else «дд» hangs in «Просрочено» on its own."""
        item, text = main.item, main.segment.text
        if item.type == ItemType.NOTE:  # the line itself: its deed is the clauses that are not only its term
            clauses = [c.strip() for c in re.split(r"[,;]", text)]
            item.title = ", ".join(c for c in clauses if any(not _droppable(w) for w in _words(c)))[:200] or item.title
        item.start_at, item.end_at, item.all_day = piece.item.start_at, piece.item.end_at, piece.item.all_day
        if _DD_RE.search(text):
            item.type = ItemType.DEADLINE
        elif item.type == ItemType.NOTE:
            item.type = ItemType.TASK

    def _one_note(self, msg: IncomingMessage, seg: Segment, noted: set[int]) -> list[Draft]:
        if seg.idx in noted:
            return []
        noted.add(seg.idx)
        return self.note_drafts(msg, [seg])
