"""work / it: hh.ru links -> vacancy cards, the funnel (отклик → собес → оффер) and interviews in the calendar."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from html import escape
from typing import TYPE_CHECKING, Any

import httpx
from aiogram.types import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup

from planner.features.links.common import is_only_noise, linked, strip_links
from planner.models import IncomingMessage, Item, ItemStatus, ItemType
from planner.text.dates import TimeInput, fmt_when, parse_date_input, parse_time_input

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.repo.small import PendingInput

log = logging.getLogger(__name__)

WORK_ROLES = frozenset({"work", "it"})
HH_RE = re.compile(r"(?:https?://)?(?<![\w.-])(?:[\w-]+\.)*hh\.ru/vacancy/(\d+)[^\s<>\"']*", re.IGNORECASE)
API_URL = "https://api.hh.ru/vacancies/{}"
HEADERS = {"User-Agent": "planner-bot/0.1 (personal)"}
STATUSES = ("new", "applied", "interview", "offer", "rejected")
ACTIVE_STATUSES = ("new", "applied", "interview", "offer")
STATUS_LABELS = {"new": "новая", "applied": "отклик", "interview": "собес", "offer": "оффер", "rejected": "отказ"}
BUTTONS = (("Откликнулся", "applied"), ("Собес", "interview"), ("Оффер", "offer"), ("Отказ", "rejected"))
CURRENCY = {"RUR": "₽", "RUB": "₽", "USD": "$", "EUR": "€", "KZT": "₸"}
NO_SALARY = "з/п не указана"
INTERVIEW_PENDING = "links_interview"
INTERVIEW_PROMPT = "Когда собес? дата и время, например: 21.10 15:00"
INTERVIEW_HINT = "Не понял. Пример: 21.10 15:00, завтра 11:00 или пт 14:30–15:30."
INTERVIEW_ALARMS = ["-P1D", "-PT2H"]
REQUIREMENTS_LIMIT = 300


@dataclass
class Vacancy:
    id: int
    hh_id: str
    url: str
    title: str
    company: str | None
    salary: str | None
    requirements: str | None
    status: str
    item_id: int | None
    source_chat_id: int | None
    source_msg_id: int | None
    source_thread_id: int | None

    @classmethod
    def from_row(cls, row: Any) -> Vacancy:
        r = dict(row)
        return cls(**{k: r[k] for k in cls.__dataclass_fields__})


# --- hh.ru API --------------------------------------------------------------------


def format_salary(salary: dict[str, Any] | None) -> str:
    if not salary or (salary.get("from") is None and salary.get("to") is None):
        return NO_SALARY
    cur = CURRENCY.get(str(salary.get("currency") or ""), str(salary.get("currency") or ""))
    parts = []
    if salary.get("from") is not None:
        parts.append(f"от {int(salary['from']):,}".replace(",", " "))
    if salary.get("to") is not None:
        parts.append(f"до {int(salary['to']):,}".replace(",", " "))
    return " ".join(parts) + (f" {cur}" if cur else "")


def _clean(text: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", "", text).split())


def parse_vacancy(data: dict[str, Any]) -> dict[str, str | None]:
    skills = [str(s.get("name")) for s in data.get("key_skills") or [] if s.get("name")]
    requirements = ", ".join(skills) if skills else _clean(str((data.get("snippet") or {}).get("requirement") or ""))
    if requirements and len(requirements) > REQUIREMENTS_LIMIT:
        requirements = requirements[: REQUIREMENTS_LIMIT - 1] + "…"
    return {
        "title": str(data.get("name") or "").strip() or None,
        "company": str((data.get("employer") or {}).get("name") or "").strip() or None,
        "salary": format_salary(data.get("salary") or data.get("salary_range")),
        "requirements": requirements or None,
    }


async def fetch_vacancy(http: httpx.AsyncClient | None, hh_id: str) -> dict[str, Any] | None:
    url = API_URL.format(hh_id)
    try:
        if http is None:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(url, headers=HEADERS)
        else:
            resp = await http.get(url, headers=HEADERS)
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError):
        log.warning("hh.ru vacancy %s: fetch failed", hh_id)
        return None
    return data if isinstance(data, dict) else None


# --- storage ----------------------------------------------------------------------


async def get(ctx: AppContext, vid: int) -> Vacancy | None:
    row = await ctx.db.fetchone("SELECT * FROM vacancies WHERE id = ?", (vid,))
    return Vacancy.from_row(row) if row else None


async def get_by_hh(ctx: AppContext, hh_id: str) -> Vacancy | None:
    row = await ctx.db.fetchone("SELECT * FROM vacancies WHERE hh_id = ?", (hh_id,))
    return Vacancy.from_row(row) if row else None


async def save(ctx: AppContext, hh_id: str, msg: IncomingMessage, http: httpx.AsyncClient | None) -> Vacancy:
    data = await fetch_vacancy(http, hh_id)
    fields = parse_vacancy(data) if data else {"title": None, "company": None, "salary": None, "requirements": None}
    now = ctx.clock.now().isoformat()
    vid = await ctx.db.execute(
        "INSERT INTO vacancies (hh_id, url, title, company, salary, requirements, status, source_chat_id,"
        " source_msg_id, source_thread_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'new', ?, ?, ?, ?, ?)",
        (hh_id, f"https://hh.ru/vacancy/{hh_id}", fields["title"] or f"Вакансия {hh_id}", fields["company"],
         fields["salary"], fields["requirements"], msg.chat_id, msg.msg_id, msg.thread_id, now, now),
    )
    vacancy = await get(ctx, vid)
    assert vacancy is not None
    return vacancy


async def set_fields(ctx: AppContext, vid: int, **fields: Any) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    await ctx.db.execute(
        f"UPDATE vacancies SET {sets}, updated_at = ? WHERE id = ?",
        [*fields.values(), ctx.clock.now().isoformat(), vid],
    )


# --- card -------------------------------------------------------------------------


def render_card(v: Vacancy) -> tuple[str, InlineKeyboardMarkup]:
    lines = [f"💼 <b>{escape(v.title)}</b>"]
    if v.company:
        lines.append(f"🏢 {escape(v.company)}")
    if v.salary:
        lines.append(f"💰 {escape(v.salary)}")
    if v.requirements:
        lines.append(f"📋 {escape(v.requirements)}")
    if v.company is None and v.salary is None:
        lines.append("hh.ru не ответил, сохранил ссылку")
    lines.append(linked(v.url.removeprefix("https://"), v.url))
    lines.append(f"Статус: {STATUS_LABELS.get(v.status, v.status)}")
    row = [InlineKeyboardButton(text=label, callback_data=f"l:vac:{v.id}:{status}") for label, status in BUTTONS]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=[row])


async def handle_links(ctx: AppContext, msg: IncomingMessage, http: httpx.AsyncClient | None) -> bool:
    """Save every hh.ru vacancy in the message and reply with its card. True = nothing else to parse."""
    matches = list(HH_RE.finditer(msg.text or ""))
    if not matches:
        return False
    seen: set[str] = set()
    for m in matches:
        hh_id = m.group(1)
        if hh_id in seen:
            continue
        seen.add(hh_id)
        vacancy = await get_by_hh(ctx, hh_id)
        if vacancy is not None and msg.edited_date is not None:
            continue  # an edit of a message whose links were already handled
        if vacancy is None:
            vacancy = await save(ctx, hh_id, msg, http)
        text, kb = render_card(vacancy)
        await ctx.tg.send(text, thread_id=msg.thread_id, kb=kb, reply_to=msg.msg_id, chat_id=msg.chat_id)
    return is_only_noise(strip_links(msg.text, [m.span() for m in matches]))


async def vacancy_action(
    ctx: AppContext, vid: int, status: str, *, chat_id: int, thread_id: int | None, card_msg_id: int
) -> str:
    """Funnel button. «Собес» also asks for the date and time (a pending reply)."""
    vacancy = await get(ctx, vid)
    if vacancy is None or status not in STATUSES:
        return "Вакансия не найдена"
    await set_fields(ctx, vid, status=status)
    vacancy.status = status
    text, kb = render_card(vacancy)
    await ctx.tg.edit(card_msg_id, text, kb=kb, chat_id=chat_id)
    if status == "interview":
        prompt_id = await ctx.tg.send(
            INTERVIEW_PROMPT, thread_id=thread_id, reply_to=card_msg_id, chat_id=chat_id,
            kb=ForceReply(selective=False, input_field_placeholder="21.10 15:00"),
        )
        await ctx.pending.add(chat_id, prompt_id, INTERVIEW_PENDING, payload={"vacancy_id": vid})
        return "Жду дату и время"
    return f"Статус: {STATUS_LABELS[status]}"


# --- interview --------------------------------------------------------------------


def parse_when(text: str, today: date) -> tuple[date, TimeInput] | None:
    """'завтра 11:00', 'пт 14:30–15:30', a date with a time, or a bare date (all day)."""
    t = " ".join(text.strip().lower().split())
    head, _, tail = t.rpartition(" ")
    if head:
        ti = parse_time_input(tail)
        day = parse_date_input(re.sub(r"\s+(?:в|во|с)$", "", head), today)
        if ti is not None and day is not None:
            return day, ti
    day = parse_date_input(t, today)
    return (day, TimeInput(None, None, all_day=True)) if day is not None else None


async def schedule_interview(ctx: AppContext, vacancy: Vacancy, day: date, ti: TimeInput) -> Item:
    tz = ctx.clock.tz
    start = datetime.combine(day, ti.start or time(), tzinfo=tz)
    end = datetime.combine(day, ti.end, tzinfo=tz) if ti.end else None
    existing = await ctx.items.get(vacancy.item_id) if vacancy.item_id else None
    if existing is not None and existing.is_open and existing.id is not None:
        item = await ctx.actions.update(existing.id, action="interview", start_at=start, end_at=end,
                                        all_day=ti.all_day)
        if item.status == ItemStatus.PROPOSED:
            item = await ctx.actions.accept(existing.id)
        return item
    repeat = vacancy.requirements or "темы из вакансии"
    draft = Item(
        type=ItemType.EVENT, title=f"Собес: {vacancy.company or vacancy.title}", topic="work",
        start_at=start, end_at=end, all_day=ti.all_day,
        source_chat_id=vacancy.source_chat_id, source_msg_id=vacancy.source_msg_id,
        source_thread_id=vacancy.source_thread_id,
        meta={"description": f"Повторить: {repeat}\n{vacancy.url}", "alarms": list(INTERVIEW_ALARMS),
              "vacancy_id": vacancy.id},
    )
    (created,) = await ctx.actions.propose([draft], actor="user")
    assert created.id is not None
    item = await ctx.actions.accept(created.id)
    await set_fields(ctx, vacancy.id, item_id=item.id, status="interview")
    return item


async def handle_interview_reply(ctx: AppContext, pending: PendingInput, msg: IncomingMessage) -> None:
    """Pending handler for the «Когда собес?» prompt."""
    parsed = parse_when(msg.text, ctx.clock.today())
    if parsed is None:
        await ctx.tg.send(INTERVIEW_HINT, thread_id=msg.thread_id, reply_to=msg.msg_id, chat_id=msg.chat_id)
        return
    vacancy = await get(ctx, int(pending.payload.get("vacancy_id") or 0))
    await ctx.pending.delete(pending.id)
    if vacancy is None:
        await ctx.tg.send("Вакансия не найдена.", thread_id=msg.thread_id, reply_to=msg.msg_id, chat_id=msg.chat_id)
        return
    item = await schedule_interview(ctx, vacancy, *parsed)
    when = fmt_when(item.start_at, item.end_at, item.all_day, ctx.clock.today())
    note = f"📅 {escape(item.title)}: {when}" + (" — в календаре" if ctx.calendar.enabled else "")
    await ctx.tg.edit(pending.prompt_msg_id, note, chat_id=msg.chat_id)


# --- /funnel ----------------------------------------------------------------------


async def funnel_text(ctx: AppContext) -> str:
    rows = await ctx.db.fetchall("SELECT status, COUNT(*) FROM vacancies GROUP BY status")
    counts = {r[0]: int(r[1]) for r in rows}
    if not counts:
        return "💼 Воронка пуста: пришли ссылку hh.ru в work или it."
    lines = ["💼 <b>Воронка</b>", " · ".join(f"{STATUS_LABELS[s]}: {counts.get(s, 0)}" for s in STATUSES)]
    marks = ", ".join("?" for _ in ACTIVE_STATUSES)
    active = [Vacancy.from_row(r) for r in await ctx.db.fetchall(
        f"SELECT * FROM vacancies WHERE status IN ({marks}) ORDER BY updated_at DESC, id DESC LIMIT 30",
        ACTIVE_STATUSES,
    )]
    if active:
        lines += ["", "<b>В работе</b>"]
        for v in active:
            company = f" — {escape(v.company)}" if v.company else ""
            lines.append(f"• {linked(v.title, v.url)}{company} · {STATUS_LABELS[v.status]}")
    return "\n".join(lines)
