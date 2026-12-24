"""Chat with the paid model: every text in the «бот» topic gets an answer.

The system prompt is the bot's role, the owner's profile (about.md in his folder, written once by hand) and facts from
the settings; each question carries the current plan, so «успею ли я сдать отчёт до четверга?» is answered from the
real data. Recent turns of the same chat give follow-ups context. Another person's context (planner/tenants.py)
gets his own role and no owner profile or history tools. The answer itself never changes the plan: news the same call
marks for capture is recorded by the code (services/capture), actions wait for «Да» (services/chat_actions).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from html import escape, unescape
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardMarkup

from planner import guards
from planner.guards import claims_deed
from planner.llm.base import BudgetExceeded, CallDeadline, LLMError, PoolExhausted, ProviderUnavailable
from planner.models import IncomingMessage, Item, ItemStatus, ItemType
from planner.services import capture, chat_actions, hints, history, parse, plan_check, plan_input, rights, subjects
from planner.services.dedupe import OPEN
from planner.text import importance, tone
from planner.text.answer import Numbered, Pick, picked, render
from planner.text.asked import no_deed
from planner.text.dates import WEEKDAY_UPPER, fmt_day
from planner.text.html import to_html
from planner.text.ru import clip
from planner.text.study import when as study_when
from planner.topics import IGNORED_ROLES, NO_LLM_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

# A message of his in summary or itmo answered as in «бот» (services/plan_input): the topic it was written in
WRITTEN_IN: ContextVar[str | None] = ContextVar("written_in", default=None)


@contextmanager
def written_in(topic: str | None) -> Iterator[None]:
    """Inside: the model is told the message was written in this plan topic (its news belongs there by default)."""
    token = WRITTEN_IN.set(topic)
    try:
        yield
    finally:
        WRITTEN_IN.reset(token)


# The owner's chat may also propose an action (applied only after «Да») or name a history tool (services/history)
_TOOL_FIELDS = ("tool", "tool_query", "tool_topic", "tool_from", "tool_to")
OWNER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"text": {"type": "string"}, "refs": {"type": "array", "items": {"type": "integer"}},
                   "action": {"type": "string"}, "action_arg": {"type": "string"},
                   **{f: {"type": "string"} for f in _TOOL_FIELDS}},
    "required": ["text", "refs", "action", "action_arg", *_TOOL_FIELDS],
    "additionalProperties": False,
}
# asks_capture on: the same call also says whether the message is news for the plan (services/capture)
CAPTURE_SCHEMA: dict[str, Any] = {
    **OWNER_SCHEMA,
    "properties": {**OWNER_SCHEMA["properties"], **{f: {"type": "string"} for f in capture.FIELDS}},
    "required": [*OWNER_SCHEMA["required"], *capture.FIELDS],
}
HISTORY_HINT = "(это вопрос по истории его плана и сообщений: выбери инструмент)"
HISTORY_TURNS = 6  # a question and an answer are two
HISTORY_WINDOW = timedelta(hours=3)
PLAN_DAYS = 14
LIST_LIMIT = 40
HIDDEN = frozenset(NO_LLM_ROLES | IGNORED_ROLES)  # items the model never sees: docs, reminds and the like
NOTE_ROLES_SHOWN = ("it", "work")  # ideas (it) and vacancies (work); me is not looked at
NOTES_LIMIT = 5  # every turn pays for them: a short tail unless the talk is about his ideas
NOTE_CHARS = 200
NOTES_LIMIT_FULL = 20
NOTE_CHARS_FULL = 500
NOTES_DAYS = 90
NOT_DONE = ("Этого я не делал: сам план не меняю. Перенести пункт — ответь на его квитанцию «в itmo» или «без "
            "даты», или напиши «перенеси … в itmo» и нажми «Да»; убрать записанное — «Не то» под квитанцией. "
            "Закреп с планом правишь ты сам.")
NOT_DONE_BOARD = NOT_DONE.removesuffix(" Закреп с планом правишь ты сам.")
# Another person's chat: no pin, and a move by a reply only to his own roles (ctx.plan_roles), else just «без даты»
NOT_DONE_PERSON = ("Не записал: напиши дело одной строкой, пришлю квитанцию. {how} — ответь на квитанцию {reply}, "
                   "убрать записанное — «Не то» под ней.")
NOTHING_RECORDED = "Не понял, что записать в план. Напиши дело одной строкой, например «дз вычгем до 24.11»."
NOTHING_RECORDED_PERSON = "Не понял, что записать в план. Напиши дело одной строкой, например «сдать отчёт до 24.11»."
MAX_ANSWER = 3800  # Telegram allows 4096
LIMIT = 15  # plan lines an answer draws; the rest is «… и ещё N»
MAX_LEAD = 1500  # the text above such lines: room for LIMIT of them under MAX_ANSWER
MAX_TOKENS = 2000  # room for a MAX_ANSWER reply in Russian
RETRY_PAUSE = 3.0  # seconds before the second try when the provider is down
# Another person's words when the model is out (no /status: it is the owner's); his deed is kept as is
GUEST_DOWN = {"day": "На сегодня лимит модели всё", "month": "Лимит модели на этот месяц всё",
              "pools": "Модель сейчас недоступна", "error": "Модель сейчас не отвечает"}
# ...and when to try again: a limit lasts till tomorrow or the 1st, anything else a while
GUEST_LATER = {"day": "завтра", "month": "в следующем месяце"}
KEPT_AS_IS = "{why}: записал как есть, без даты и разбора."
KEPT_AS_IS_OWNER = "{why}: записал как есть, без даты и без напоминаний."  # his receipt: what the deed lacks now
# A reply to a receipt that is no date, topic or subject needs the model; a reply is no new deed to keep as is
REPLY_DOWN = "Не разобрал ответ — {why}. Попробуй {later}."


def why_down(reason: str) -> str:
    """The reason as a part of a sentence: «на сегодня лимит модели всё», «модель сейчас не отвечает»."""
    why = GUEST_DOWN[reason]
    return why[0].lower() + why[1:]


def later_of(reason: str) -> str:
    return GUEST_LATER.get(reason, "чуть позже")


class Down(str):
    """What to say instead of an answer when the model could not give one; reason: day, month, pools or error."""

    reason: str
    provider_down: bool  # the provider itself did not answer (down or out of tokens): a second call fails the same
    why: str  # the reason as a sentence start, for a receipt of a deed kept as is

    def __new__(cls, text: str, reason: str, provider_down: bool = False, why: str = "") -> Down:
        said = super().__new__(cls, text)
        said.reason = reason
        said.provider_down = provider_down
        said.why = why or GUEST_DOWN[reason]
        return said


# The owner's words, by reason; «pools» names the provider whose money or tokens ran out (_pools)
OWNER_DOWN = {"day": "на сегодня лимит запросов к модели всё, завтра продолжим",
              "month": "лимит модели на этот месяц всё, утро и напоминания приходят",
              "error": "модель сейчас не отвечает, попробуй чуть позже"}


def _pools(exc: LLMError) -> tuple[str, str]:
    """(his answer, the receipt's reason) when the paid provider is out: Anthropic's balance or GigaChat's pools,
    by the provider the error names (the facade lists them: «… no tokens left: ['anthropic']»)."""
    if "anthropic" in str(exc).lower():
        return ("на счёте Anthropic кончились деньги, отвечу после пополнения в консоли (расход — /status)",
                "На счёте Anthropic кончились деньги")
    return ("у GigaChat кончились токены во всех пулах, отвечу после пополнения (расход — /status)",
            "У GigaChat кончились токены")


def _down(ctx: AppContext, reason: str, *, provider_down: bool = False, exc: LLMError | None = None) -> Down:
    if ctx.runs_instance:  # the host's words: his model, his limits, his /status and console to top up
        if reason == "pools":
            text, why = _pools(exc or LLMError(""))
            return Down(text, reason, provider_down, why)
        return Down(OWNER_DOWN[reason], reason, provider_down)
    return Down(f"{GUEST_DOWN[reason]}: ответить сейчас не могу, спроси {later_of(reason)}.", reason, provider_down)
# Only these are worth a second paid call; a refusal or a cut-off answer would come back the same.
_BROKEN_OUTPUT_RE = re.compile(r"invalid JSON|not an object|output misses|unexpected .* response", re.I)
# matches reach the model only when the talk is about them: otherwise it retells them unasked (quotes: markets)
NOTES_RE = re.compile(r"иде[яюией]|замет|ваканс|хоч[уе]|мысл|развей|развить|придума", re.I)
SPORT_RE = re.compile(r"футбол|матч|лч|лиг|игра[еюё]т|сыгра", re.I)

ROLE = """Ты — ассистент внутри личного Telegram-бота-планера владельца. Бот сам ведёт его план: читает \
закреплённое сообщение с планом недели и задачи по учёбе, присылает утренний план, вечернюю сводку, итог \
недели и котировки. Ты отвечаешь на сообщения владельца в отдельном топике «бот».

Как отвечать:
- отвечай ровно на то, что спросили или сказали, и больше ни на что: обычно 1–3 предложения, план или \
список — только если о нём просят; тон и обращение — как в профиле владельца (если профиля нет — \
неформально на «ты»); без канцелярита, мотивационных фраз и пересказа его же слов;
- не добавляй то, о чём не спрашивали: котировки, футбол, портфель, работу, зал, другие дела — только по \
прямому вопросу; не предлагай свои услуги («если нужно — соберу…») и не задавай встречных вопросов, \
кроме одного, без которого ответить нельзя;
- если он просто сообщает новость («выложили дз до 24.11») и этого ещё нет в плане ниже — коротко \
подтверди и дай готовую строку для его закреплённого сообщения в summary внутри <code>…</code>, короткую, \
в его стиле, с датой: <code>дз вычгем до 24.11</code>; он скопирует её тапом;
- «Позже (дальше 14 дней)» в плане ниже — тоже его план: эти дела можно переносить, закрывать и показывать;
- про его дела, сроки и загрузку — только по данным ниже, ничего не придумывай; если данных нет, так и скажи;
- сколько дней до срока, уже посчитано в скобках («через 4 дн.»): бери оттуда и не пересчитывай;
- «сегодня», «завтра», «через N дн.» в скобках — единственная правда о днях: если на завтра в плане ничего нет, \
так и скажи («завтра пусто»), не подменяй ближайшим днём с делами;
- его заметки из топиков it, work и me — это идеи и мысли; если просит развить идею, опирайся на них;
- план ты сам не меняешь и никогда не пишешь, что сделал («добавил в план», «перенёс», «удалил», \
«отредачил», «поправил», «обновил», «напомню»): \
бот меняет план только по кнопке «Да» под твоим предложением (см. «Действия»); добавить дело — правка его \
закреплённого сообщения, её делает он сам; перенести дело в другую тему или снять дату — действие move; \
напоминание он ставит сам сообщением «напомни … в …» в этом топике; не придумывай, кто что может править: \
если не умеешь, честно скажи «не умею»;
- у тебя нет интернета: про свежие новости и курсы, которых нет в данных ниже, честно скажи, что не знаешь;
- не давай персональных инвестиционных рекомендаций (купить/продать конкретную бумагу), можно объяснять и \
рассуждать в общем;
- если ответ — перечень пунктов из плана ниже (пары, дела, дедлайны), не переписывай их: верни их номера (#N из \
плана) в refs, бот сам покажет их с датами, временем и ссылками; text тогда — одна короткая фраза-вывод без дат и \
названий из плана; если вопрос не про перечень (совет, рассуждение, новость), refs пустой, а text — ответ как \
обычно. Пример: «что у меня завтра» → text «Две пары и один дедлайн.», refs [2, 3, 9]. Пример: «как думаешь, \
успею всё до пятницы?» → text — 2–3 предложения, refs [];
- оформление — только HTML-теги Telegram: <b>жирный</b> для заголовков и дней, <i>курсив</i> для пометок,
  <code>моноширинный</code> для кода и команд; списки — строками с «•»; 1–2 уместных эмодзи можно;
  длинный план — блоками по дням с пустой строкой между ними; без markdown (звёздочек, решёток)."""


def _swap(text: str, start: str, end: str, new: str) -> str:
    """text with the bullet that starts with `start` and ends with `end` replaced by `new`."""
    i = text.index(start)
    j = text.index(end, i) + len(end)
    return text[:i] + new + text[j:]


# With asks_capture the bot records news itself: no line to copy into the pinned message, no «add = edit it»
ROLE_CAPTURE = _swap(_swap(
    ROLE, "- если он просто сообщает новость", "тапом;\n",
    "- если он сообщает новость, которой ещё нет в плане ниже, не пересказывай её и не давай строку для закрепа: \
заполни capture (см. «Запись в план»);\n"),
    "- план ты сам не меняешь", "«не умею»;\n",
    "- план ты сам не меняешь и никогда не пишешь, что сделал («добавил в план», «записал», «перенёс», «удалил», \
«отредачил», «поправил», «обновил», «напомню»): что записано, бот скажет сам по факту; перенести дело \
в другую тему или снять дату — действие move \
с кнопкой «Да»; убрать записанное — кнопка «Не то» под квитанцией; напоминание он ставит сам сообщением \
«напомни … в …» в этом топике; не придумывай, кто что может править: если не умеешь, честно скажи «не умею»;\n")

# Another person's chat (planner/tenants.py): his own plan in his private chat, no profile, summaries or quotes.
# Not a student's planner either: he may work, or study elsewhere.
PERSON_INTRO = """Ты — ассистент внутри Telegram-бота-планера одного человека. Бот ведёт его план из того, что он \
пишет сюда, присылает утренний план и напоминает о дедлайнах. Ты отвечаешь на его сообщения в личном чате с ботом."""
_OWNER_INTRO = ROLE.split("\n\n", 1)[0]
# ...and in the rules: no profile of the owner's, no quotes, football, portfolio or gym to keep quiet about, no note
# topics (his notes are notes by meaning), no topic to write in: his chat (after BOARD_SWAPS: no pin either)
PERSON_SWAPS = (
    ("тон и обращение — как в профиле владельца (если профиля нет — неформально на «ты»)",
     "тон и обращение — неформально, на «ты»"),
    ("котировки, футбол, портфель, работу, зал, другие дела", "другие дела"),
    ("сообщает новость («выложили дз до 24.11»)", "сообщает новость («сдать отчёт до 24.11»)"),
    ("его заметки из топиков it, work и me — это идеи и мысли", "его заметки — это идеи и мысли"),
    (" в этом топике", " здесь"),
)
# summary is his only topic: a move takes the date off and nothing else (chat_actions)
ONE_ROLE_SWAP = ("перенести дело в другую тему или снять дату — действие move", "снять дату — действие move")


# plan_source board: the plan is the bot's own posts in summary and itmo, his news comes here — never «his pin»
BOARD_SWAPS = (
    ("читает закреплённое сообщение с планом недели и задачи по учёбе",
     "ведёт его план и показывает его своими сообщениями: календарь на две недели в топике summary, учёба в itmo"),
    ("дай готовую строку для его закреплённого сообщения в summary внутри <code>…</code>, короткую, в его стиле, с "
     "датой: <code>дз вычгем до 24.11</code>; он скопирует её тапом", "скажи, что записать его можно, написав "
     "дело одной строкой"),
    ("добавить дело — правка его закреплённого сообщения, её делает он сам", "добавить дело он пишет сюда"),
    (" и не давай строку для закрепа", ""),
)


def role_of(ctx: AppContext, *, capture_on: bool, board: bool = False, roles: tuple[str, ...] = ()) -> str:
    """The rules of the chat model: the owner's as they are (board: no pin); another person's with his intro, no pin,
    and none of the owner's topics, profile or hobbies. roles: his plan topics (ctx.plan_roles)."""
    role = ROLE_CAPTURE if capture_on else ROLE
    if ctx.forum:  # his topics, pin and hobbies; a private chat (a guest, the solo owner) has none
        for old, new in BOARD_SWAPS if board else ():
            role = role.replace(old, new)
        return role
    role = role.replace(_OWNER_INTRO, PERSON_INTRO, 1)
    for old, new in (*BOARD_SWAPS, *PERSON_SWAPS, *([ONE_ROLE_SWAP] if len(roles) <= 1 else [])):
        role = role.replace(old, new)
    return role


def about_text(ctx: AppContext) -> str:
    """The owner's profile, written once by hand (about.md in his folder); empty if there is none yet."""
    path = ctx.path("about.md")
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _when(ctx: AppContext, item: Item) -> str:
    if item.start_at is None:
        return "без даты"
    local = ctx.clock.local(item.start_at)
    left = (local.date() - ctx.clock.today()).days
    rel = {0: "сегодня", 1: "завтра", -1: "вчера"}.get(left, f"через {left} дн." if left > 0 else f"{-left} дн. назад")
    day = fmt_day(local.date())
    return f"{day} ({rel})" if item.all_day else f"{day} {local:%H:%M} ({rel})"


def _line(ctx: AppContext, item: Item, roles: tuple[str, ...] | None = None) -> str:
    """roles: another person's plan topics (ctx.plan_roles): his line names where it lies only when he has more
    than summary, and a topic outside them (an older line of his) as summary."""
    kind = {ItemType.DEADLINE: " (дедлайн)", ItemType.EVENT: " (событие)"}.get(item.type, "")
    where = item.topic
    if roles is not None:
        where = (where if where in roles else "summary") if len(roles) > 1 else None
    topic = f" · {where}" if where else ""  # where it lies: without it the model guesses the topic
    said = {importance.HIGH: " · важное", importance.LOW: " · не горит"}.get(str(item.meta.get(importance.KEY)), "")
    return f"{_when(ctx, item)}: {' '.join(item.title.split())}{kind}{topic}{said}"


def _pick(item: Item, day: date | None) -> Pick:
    """A timed event is drawn in its day's block (a class), the rest as work with its date."""
    lesson = item.type == ItemType.EVENT and item.start_at is not None and not item.all_day
    return Pick(item, day, lesson=lesson)


async def facts(ctx: AppContext) -> str:
    kv = await ctx.kv.all()
    # The training time is a gym habit: said when the person has gym days
    lines = [f"- тренировки обычно в {kv.get('training_time')}"] if kv.get("gym_days") else []
    if kv.get("lab_day"):
        lines.append(f"- лабы делает по дню: {kv['lab_day']}")
    for c in kv.get("classes") or []:
        every = "каждую неделю" if c.get("every", "week") == "week" else "раз в 2–3 недели"
        lines.append(f"- пара «{c.get('title')}»: {c.get('day')} {c.get('start')}–{c.get('end')}, {every}")
    return "\n".join(lines)


async def plan_text(ctx: AppContext, *, sport: bool = True, exclude: frozenset[int] = frozenset(),
                    picks: dict[int, Pick] | None = None) -> str:
    """Active items for the next two weeks, undated tasks and overdue deadlines; docs never leave the server.
    exclude: items left out (an edited news message's own: the model would call the news «already planned»).
    The lines are numbered («#3 …»): the model answers a list with the numbers, `picks` gets number → item."""
    from planner.services.agenda import active_between, day_start
    from planner.services.dedupe import unique

    today = ctx.clock.today()
    dated = [(d, i) for d, i in await active_between(ctx, today - timedelta(days=7), today + timedelta(days=PLAN_DAYS))
             if i.topic not in HIDDEN and (d >= today or i.type == ItemType.DEADLINE)
             and (sport or i.topic != "sport") and i.id not in exclude]
    items = unique(ctx, [i for _, i in dated])
    # Past the window: open deadlines and dated tasks (no classes, no events) — the board shows them in «Позже»
    later = [i for i in await ctx.items.query(
        statuses=[ItemStatus.ACTIVE], types=(ItemType.DEADLINE, ItemType.TASK), recurring=False,
        start_from=day_start(ctx, today + timedelta(days=PLAN_DAYS)))
        if i.topic not in HIDDEN and not i.meta.get("schedule_key") and (sport or i.topic != "sport")
        and i.id not in exclude]
    undated = [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE], undated=True)
               if i.topic not in HIDDEN and i.type != ItemType.NOTE and i.id not in exclude]
    by_day: dict[Any, list[str]] = {}
    for d, i in dated:
        if i in items:
            by_day.setdefault(d, []).append(" ".join(i.title.split()))
    lines = []
    for label, d in (("Сегодня", today), ("Завтра", today + timedelta(days=1))):  # the model tends to swap days
        lines.append(f"{label} ({fmt_day(d)}): " + ("; ".join(dict.fromkeys(by_day.get(d, []))) or "пусто"))
    first: dict[int | None, date] = {}
    for d, i in dated:
        first.setdefault(i.id, d)  # a repeated item is drawn on its first day here
    roles = None if ctx.forum else await ctx.plan_roles()  # a private chat has no forum topics
    numbered = Numbered.of([(_line(ctx, i, roles), _pick(i, first.get(i.id))) for i in items[:LIST_LIMIT]]
                           + [(_line(ctx, i, roles), _pick(i, None)) for i in later[:LIST_LIMIT]]
                           + [(_line(ctx, i, roles), _pick(i, None)) for i in undated[:LIST_LIMIT]])
    shown = [f"- {line}" for line in numbered.lines]
    if picks is not None:
        picks.update(numbered.picks)
    if roles is None:
        lines += ["", f"План на {PLAN_DAYS} дней (после «·» — топик, где лежит дело):"]
    else:
        lines += ["", f"План на {PLAN_DAYS} дней" + (" (после «·» — тема, где лежит дело):" if len(roles) > 1 else ":")]
    n_items, n_later = min(len(items), LIST_LIMIT), min(len(later), LIST_LIMIT)
    lines += shown[:n_items] or ["- пусто"]
    if later:
        lines += ["", f"Позже (дальше {PLAN_DAYS} дней), тоже план:"] + shown[n_items:n_items + n_later]
    if undated:
        lines += ["", "Задачи без даты:"] + shown[n_items + n_later:]
    return "\n".join(lines)


async def note_rows(ctx: AppContext, *, full: bool = False) -> list[Any]:
    """(topic, date, text) of his recent notes, newest first: the owner's messages of the note topics (it: ideas and
    IT improvements, work: vacancies; never me), another person's note items («идея: …»), in his own group too: his
    messages keep no text."""
    limit = NOTES_LIMIT_FULL if full else NOTES_LIMIT
    since = (ctx.clock.now() - timedelta(days=NOTES_DAYS)).isoformat()
    marks = ", ".join("?" for _ in NOTE_ROLES_SHOWN)
    if ctx.forum and await rights.keeps_raw_text(ctx):  # notes are messages of the note topics
        return list(await ctx.db.fetchall(
            f"SELECT topic, date, text FROM messages WHERE topic IN ({marks}) AND text IS NOT NULL AND text != ''"
            " AND date >= ? ORDER BY date DESC LIMIT ?", (*NOTE_ROLES_SHOWN, since, limit),
        ))
    # another person's notes are notes by their meaning (parse), in no topic of his: the items themselves
    return list(await ctx.items.recent_note_rows(since, limit))


async def notes_text(ctx: AppContext, *, full: bool = False) -> str | None:
    """His recent notes (note_rows): the last NOTES_LIMIT, cut to NOTE_CHARS, or the long list when the talk is
    about them; another person's are dated and with no topic named."""
    chars = NOTE_CHARS_FULL if full else NOTE_CHARS
    rows = await note_rows(ctx, full=full)
    if not rows:
        return None
    lines = []
    for topic, when, text in rows:
        body = " ".join(str(text).split())
        if len(body) > chars:
            body = body[:chars].rsplit(" ", 1)[0] + "…"
        day = f"{ctx.clock.local(datetime.fromisoformat(when)):%d.%m}"
        lines.append(f"- [{topic}, {day}] {body}" if topic is not None else f"- [{day}] {body}")
    return "Его последние заметки:\n" + "\n".join(lines)


async def not_done(ctx: AppContext) -> str:
    """What is said instead of a deed the model claims: with plan_source board there is no pin to edit; another
    person has no pin at all, and only his own topics to move a deed to."""
    if not ctx.forum:
        others = [r for r in await ctx.plan_roles() if r != capture.DEFAULT_ROLE]
        if others:
            return NOT_DONE_PERSON.format(how="Перенести пункт", reply=f"«в {others[0]}» или «без даты»")
        return NOT_DONE_PERSON.format(how="Снять дату", reply="«без даты»")
    return NOT_DONE_BOARD if await plan_input.board(ctx) else NOT_DONE


async def system_prompt(ctx: AppContext, *, capture_on: bool = False) -> str:
    # What rarely changes goes first, what changes goes last: GigaChat caches the prompt's prefix per session
    # (X-Session-ID), so a /memory fact or a hidden class must not move the role and the rules out of the cache.
    roles = await ctx.plan_roles()
    parts = [role_of(ctx, capture_on=capture_on, board=await plan_input.board(ctx), roles=roles)]
    about = about_text(ctx)  # his profile file, if his folder has one (nothing writes a guest's)
    if about:
        parts.append("О владельце:\n" + about)
    own = not rights.is_person(ctx)  # his chat may hide my.itmo classes and change the owner's settings
    parts.append(chat_actions.prompt_part(roles, own=own))
    tools = bool(await ctx.kv.get("history_tools"))  # paid second calls: on in the owner's seed, off for a guest
    if tools:
        parts.append(history.prompt_part(await history.history_topics(ctx), await ctx.vault.titles()))
    if capture_on:
        parts.append(capture.prompt_part(roles))
    parts.append("Постоянное расписание:\n" + await facts(ctx))
    remembered = await chat_actions.facts_text(ctx)
    if remembered:
        parts.append(remembered)
    # only a chat that may hide my.itmo classes is told the hidden ones (a guest's study layer has /hide): an old rule
    # in his base is not said
    hidden = [str(r) for r in await ctx.kv.get("myitmo_hide") or []] if own else []
    if hidden:  # hidden classes are not in the plan below: without this the model offers to hide what is left
        parts.append("Уже скрытые пары my.itmo (их нет в плане, не предлагай скрыть другие вместо них): "
                     + "; ".join(hidden))
    voice = await tone.part_of(ctx.kv)  # last: his tone changes only how it is said
    if voice:
        parts.append(voice)
    return "\n\n".join(parts)


async def _history(ctx: AppContext, chat_id: int, thread_id: int | None) -> list[tuple[str, str]]:
    return await ctx.turns.recent(chat_id, thread_id, ctx.clock.now() - HISTORY_WINDOW, HISTORY_TURNS)


async def _remember(ctx: AppContext, chat_id: int, thread_id: int | None, role: str, text: str) -> None:
    await ctx.turns.add(chat_id, thread_id, role, text)


async def build_content(ctx: AppContext, question: str, turns: list[tuple[str, str]], *,
                        quoted: str | None = None, exclude: frozenset[int] = frozenset(),
                        picks: dict[int, Pick] | None = None) -> str:
    now = ctx.clock.now()
    lines = [f"Сегодня {WEEKDAY_UPPER[now.weekday()].lower()}, {now:%d.%m.%Y}, сейчас {now:%H:%M} "
             "по Москве. Дни недели бери только отсюда и из дат в плане, сам не вычисляй."]
    talk = " ".join([question, quoted or "", *(text for role, text in turns if role == "user")])
    lines += ["", await plan_text(ctx, sport=bool(SPORT_RE.search(talk)), exclude=exclude, picks=picks)]
    extras = [await notes_text(ctx, full=bool(NOTES_RE.search(talk)))]
    for section in ctx.assistant_sections:  # features add what they know (markets: quotes and headlines)
        try:
            extras.append(await section(ctx, talk))
        except Exception:
            log.exception("assistant section %s failed", getattr(section, "__name__", section))
    lines += [part for extra in extras if extra for part in ("", extra)]
    if turns:
        lines += ["", "Предыдущие сообщения этого диалога:"]
        lines += [f"{'Собеседник' if role == 'user' else 'Ты'}: {text}" for role, text in turns]
    if quoted:
        lines += ["", f"Он отвечает на сообщение: «{quoted}»"]
    topic = WRITTEN_IN.get()
    if topic:
        lines += ["", f"Это сообщение он написал не в «бот», а в топике {topic}, где висит план: если тема дела из "
                      f"текста не следует, capture_topic = {topic}."]
    lines += ["", f"Новое сообщение: {question}"]
    return "\n".join(lines)


# the reply, the action, the news to record, and the news the action pushed out (one intent per message: said)
Asked = tuple[str, chat_actions.Proposed | None, capture.Wanted | None, str | None]
LINE_NOT_RECORDED = "Не записал: «{lines}»{more}. Пришли отдельно."
LEFT_LINES = 3
SECOND_NOT_RECORDED = "Второе не записал: «{lines}» — пришли его отдельным сообщением."


async def _complete(ctx: AppContext, question: str, turns: list[tuple[str, str]], *,
                    quoted: str | None, capture_on: bool, exclude: frozenset[int] = frozenset(),
                    picks: dict[int, Pick] | None = None) -> dict[str, Any] | str:
    """The model's answer as a dict, or the text to say instead when it cannot answer. picks: the plan's
    numbers → items, for the answer's refs."""
    system = await system_prompt(ctx, capture_on=capture_on)
    schema = CAPTURE_SCHEMA if capture_on else OWNER_SCHEMA
    content = await build_content(ctx, question, turns, quoted=quoted, exclude=exclude, picks=picks)
    variant = "-capture" if capture_on else ""  # each system prompt caches on its own
    session = f"dayilik-assistant{variant}-{ctx.clock.today().isoformat()}"
    for attempt in (1, 2):  # the model now and then answers with broken JSON: one more try costs little
        try:
            got = await ctx.llm.complete("assistant", schema, "text", system=system, content=content,
                                         max_tokens=MAX_TOKENS, session=session)
            return got if isinstance(got, dict) else {}
        except BudgetExceeded as exc:
            if "month" in str(exc):  # another person's monthly ceiling (planner/tenants.py)
                return _down(ctx, "month")
            return _down(ctx, "day")
        except PoolExhausted as exc:
            return _down(ctx, "pools", provider_down=True, exc=exc)
        except LLMError as exc:
            log.warning("assistant failed (attempt %d): %s: %s", attempt, type(exc).__name__, exc)
            down = isinstance(exc, ProviderUnavailable)
            # past the deadline a second try would outlive the deploy's GRACE (llm.base.CALL_DEADLINE)
            if attempt == 2 or isinstance(exc, CallDeadline) or not (down or _BROKEN_OUTPUT_RE.search(str(exc))):
                return _down(ctx, "error", provider_down=down)
            if down:
                await asyncio.sleep(RETRY_PAUSE)
    return {}


async def capture_again(ctx: AppContext, msg: IncomingMessage, exclude: frozenset[int]
                        ) -> capture.Wanted | Down | None:
    """The capture of an edited news message, asked anew with the plan as it was before the message (its own
    items left out). Nothing is said or remembered: the receipt shows the outcome. None: not news now, or the
    model could not answer; another person's edit it could not read at all is that Down (he is told)."""
    turns = await _history(ctx, msg.chat_id, msg.thread_id)
    data = await _complete(ctx, msg.text, turns, quoted=None, capture_on=True, exclude=exclude)
    if isinstance(data, Down) and not ctx.runs_instance:  # the host learns of his model's state from /status
        return data
    if isinstance(data, str) or chat_actions.normalize(str(data.get("action") or ""),
                                                       str(data.get("action_arg") or "")) is not None:
        return None
    wanted = capture.from_answer(data, await ctx.plan_roles(), said=msg.text)
    return wanted if wanted is not None and wanted.mode == "yes" else None


async def _ask(ctx: AppContext, question: str, *, chat_id: int, thread_id: int | None,
               quoted: str | None, ask_history: bool = False, capture_on: bool = False,
               said: str | None = None) -> Asked:
    """The reply (HTML-escaped) and, in the owner's chat, the action the message asks for and the news to record
    (capture_on), if any. An action outranks a history tool, a tool outranks a capture; an action and news both
    come back only for done, drop and skip, else the news is the dropped one."""
    turns = await _history(ctx, chat_id, thread_id)
    asked = f"{question} {HISTORY_HINT}" if ask_history else question
    picks: dict[int, Pick] = {}
    data = await _complete(ctx, asked, turns, quoted=quoted, capture_on=capture_on, picks=picks)
    if isinstance(data, str):
        return data, None, None, None
    text = str(data.get("text") or "").strip()
    got = data.get("refs")
    lines = Numbered((), picks)
    refs: list[Any] = got if isinstance(got, list) and picked(got, lines) else []
    proposed = chat_actions.normalize(str(data.get("action") or ""), str(data.get("action_arg") or ""))
    asked_fact = chat_actions.remember_asked(question)
    if guards.kept_fact(proposed, asked_fact):
        proposed = asked_fact
    tools = bool(await ctx.kv.get("history_tools")) and proposed is None  # on in the owner's seed
    query = history.from_answer(data, await history.history_topics(ctx)) if tools else None
    if query is not None:  # the model asked for a tool: the answer comes from the found lines
        html = await history.answer(ctx, question, query)
        await _remember(ctx, chat_id, thread_id, "user", said or question)
        await _remember(ctx, chat_id, thread_id, "assistant", re.sub(r"<[^>]+>", "", html))
        return html, None, None, None
    wanted = capture.from_answer(data, await ctx.plan_roles(), said=said or question) if capture_on else None
    dropped = None
    if proposed is not None and wanted is not None and guards.second_request(proposed.kind):  # the news is not lost
        dropped, wanted = wanted.lines or None, None  # without a word: move, setting, remember
    moved = await chat_actions.moved_news(ctx, question, wanted.lines) if proposed is None and wanted else None
    if guards.news_of_a_move(moved):
        proposed, wanted = moved, None
    passed_over = False  # the reply may be false: it stays, what is true stands under it
    if proposed is None and claims_deed(text, question):  # the receipt or nothing: never the model's word
        text = "" if wanted is not None else await not_done(ctx)
    elif proposed is None and wanted is None and not refs:
        passed_over = await plan_check.passed_over(ctx, question, text)
    if not text and not refs and proposed is None and wanted is None:
        return "хм, модель промолчала. переформулируй?", None, None, None
    cut = MAX_LEAD if refs else MAX_ANSWER
    if len(text) > cut:
        text = text[:cut].rsplit(" ", 1)[0] + "…"
    if guards.unlike_the_plan(text, passed_over):
        text += f"\n\n{plan_check.NOT_CHANGED}"
    html = to_html(text)
    if refs:  # a list from the plan: its lines drawn by code, as /day and /dd draw them
        html = render(html, refs, lines, ctx.clock, limit=LIMIT, html=True) or html
    await _remember(ctx, chat_id, thread_id, "user", said or question)
    # a bare news: the receipt is remembered once it is built; a proposal: what reply() sends after prepare
    if (html or wanted is None) and proposed is None:
        await _remember(ctx, chat_id, thread_id, "assistant", _plain(html) if refs else text)
    return html, proposed, wanted, dropped


def _plain(html: str) -> str:
    """What he read: the HTML of a sent answer without its tags."""
    return unescape(re.sub(r"<[^>]+>", "", html))


async def answer(ctx: AppContext, question: str, *, chat_id: int, thread_id: int | None,
                 quoted: str | None = None) -> str:
    """Ask the model, remember the turn, return the reply (HTML-escaped)."""
    text, proposed, _, _ = await _ask(ctx, question, chat_id=chat_id, thread_id=thread_id, quoted=quoted)
    if proposed is not None:  # no buttons here: the answer as it was
        await _remember(ctx, chat_id, thread_id, "assistant", _plain(text))
    return text


async def reply(ctx: AppContext, question: str, *, chat_id: int, thread_id: int | None, reply_to: int | None,
                quoted: str | None = None, ask_history: bool = False,
                msg: IncomingMessage | None = None, said: str | None = None) -> int:
    """msg: the owner's message in the chat with the bot; only then news may be recorded (asks_capture), and the
    message is noted by what came of it: assistant:capture, assistant:action (a proposal with «Да») or
    assistant:question (an answer). Without msg (/q) the caller notes it."""
    capture_on = msg is not None and await capture.enabled(ctx)
    text, proposed, wanted, dropped = await _ask(ctx, question, chat_id=chat_id, thread_id=thread_id,
                                        quoted=quoted, ask_history=ask_history, capture_on=capture_on,
                                        said=said)
    if isinstance(text, Down) and msg is not None and capture_on:  # his deed too is kept, not lost
        if msg.reply_to_msg_id is not None and await capture.receipt_row(ctx, msg.chat_id, msg.reply_to_msg_id):
            # an answer to the receipt is no new deed: kept as is it would be a stray item, so he is told instead
            said = REPLY_DOWN.format(why=why_down(text.reason), later=later_of(text.reason))
            return await ctx.tg.send(said, thread_id=thread_id, reply_to=reply_to, chat_id=chat_id)
        if not no_deed(question):  # «что у меня завтра», «спасибо»: the limit line, nothing kept
            return await keep_as_is(ctx, msg, text)
    if wanted is not None and msg is not None and proposed is None:
        await ctx.metrics.note("assistant", "capture")
        return await _record(ctx, msg, wanted, text)
    named = proposed.arg if proposed is not None else ""
    kb = None
    asked_action = proposed is not None
    if proposed is not None and rights.is_person(ctx) and not chat_actions.offered(proposed):  # not his: no «Да»
        prep = chat_actions.Prepared(chat_actions.NOT_OFFERED)
    else:  # the item, the classes or the rule the model's words name, or what to say instead (then proposed is None)
        prep = await chat_actions.prepare(ctx, proposed, question)
    text = prep.text if prep.text is not None else text
    proposed, closing, caught = prep.proposed, prep.closing, prep.caught
    if msg is not None:
        await ctx.metrics.note("assistant", "action" if proposed is not None else "question")
    if proposed is not None:  # nothing changes until he presses «Да»; the model's own words could say «done»
        kb = await chat_actions.propose(ctx, proposed)
        text = closing or f"<b>Сделать?</b> {chat_actions.describe(proposed)}"
        if caught:  # exactly which classes go, so a wrong guess (a lecture instead of a lab) is seen before «Да»
            more = f"\n…и ещё {len(caught) - 3}" if len(caught) > 3 else ""
            text += "\nПопадут:\n" + "\n".join(f"• {escape(c)}" for c in caught[:3]) + more
    elif msg is not None and text and not isinstance(text, Down):  # «ответить не могу» is no answer to hint at
        line, button = await hints.hint(ctx, "answer", hints.Occasion(question))
        if line:
            text += f"\n\n{line}"
        if button is not None and prep.text is None:  # P2, under the model's own answer, never «не умею»
            kb = InlineKeyboardMarkup(inline_keyboard=[[button]])
        elif button is not None:  # dropped, never shown: no miss, no day slot spent
            await hints.give_back(ctx, button)
    news = ""
    if wanted is not None and msg is not None:  # «закрой X и добавь Y»: Y gets its own receipt, X no twin
        item_id = re.match(r"\d+", proposed.arg) if proposed is not None and proposed.kind in guards.WITH_NEWS else None
        item = await ctx.items.get(int(item_id[0])) if item_id else None  # «85:close», «85 2026-11-10 -»
        drawn = tuple(_words(f"{i.title} {study_when(ctx.clock, i)}") for i in await ctx.items.query(statuses=OPEN)
                      if i.start_at is not None)  # a plan line as the board draws it: «пр матан · вт, 20 окт»
        news, twins = _not_twins(wanted.lines, named, item.title if item is not None else "", drawn)
        if twins and not guards.news_twin(twins):
            news, twins = wanted.lines, ""
        dropped = twins or dropped  # never lost without a word: a line taken for the deed itself is said
    if dropped:
        text = "\n".join(t for t in (text, SECOND_NOT_RECORDED.format(lines=escape(dropped))) if t)
    if asked_action:  # what he saw («Перенести? …», «Не нашёл …»), never the model's own words
        await _remember(ctx, chat_id, thread_id, "assistant", _plain(text))
    sent = await ctx.tg.send(text, thread_id=thread_id, reply_to=reply_to, chat_id=chat_id, kb=kb)
    if wanted is not None and msg is not None and news:
        await _record(ctx, msg, capture.Wanted(wanted.mode, wanted.topic, news), "", beside=True)
    return sent


_DATE_RE = re.compile(r"\b\d{1,2}[.:/]\d{1,2}(?:[./]\d{2,4})?\b")


def _words(text: str) -> str:
    """«• пр матан(+ сдать дз) · вт, 20 окт» → «пр матан сдать дз вт 20 окт»: words only, one space apart."""
    return " ".join(re.findall(r"[0-9a-zа-я]+", text.lower().replace("ё", "е")))


def _not_twins(lines: str, named: str, title: str, drawn: tuple[str, ...] = ()) -> tuple[str, str]:
    """(kept, twins): a twin is no other words for the deed the action names — all its words are among the model's
    words for it, or it and the title have the same words. «пр матан до 24.11» under «закрой пр матан» is one;
    «сдать дз матан» (its words sit in «пр матан(+ сдать дз матан)») and «отчёт по лабе по физике» under «лаба
    физ» are not. drawn: the open dated items as the plan draws them (words only); a line that ends with one of
    them, «• пр матан · вт, 20 окт» or «физика: ЛР4 · до ср, 4 нояб», is that item quoted — a past day would be
    rolled a year on by the parse and dedupe would not find it."""
    covers = chat_actions.drop.covers

    def twin(line: str) -> bool:
        bare = _DATE_RE.sub(" ", line)
        return (covers(bare, named) or bool(title and covers(bare, title) and covers(title, bare))
                or any(f" {_words(line)}".endswith(f" {d}") for d in drawn))
    split = lines.splitlines()
    return "\n".join(x for x in split if not twin(x)), "\n".join(x for x in split if twin(x))


async def date_reply(ctx: AppContext, question: str, dated: tuple[str, chat_actions.Proposed | None], *,
                     chat_id: int, thread_id: int | None, reply_to: int | None) -> int:
    """«на 27е» after «на какое число?» (chat_actions.date_answer): the move with «Да», no model."""
    text, proposed = dated
    await ctx.metrics.note("assistant", "action" if proposed is not None else "question")
    kb = await chat_actions.propose(ctx, proposed) if proposed is not None else None
    await _remember(ctx, chat_id, thread_id, "user", question)
    await _remember(ctx, chat_id, thread_id, "assistant", _plain(text))
    return await ctx.tg.send(text, thread_id=thread_id, reply_to=reply_to, chat_id=chat_id, kb=kb)


def down_of(ctx: AppContext, exc: LLMError) -> Down:
    """What an error of any call of the model means: the chat meets the same ones in _complete; «напомни …»
    meets them in the reminder's own call."""
    if isinstance(exc, BudgetExceeded):
        return _down(ctx, "month" if "month" in str(exc) else "day")
    if isinstance(exc, PoolExhausted):
        return _down(ctx, "pools", provider_down=True, exc=exc)
    return _down(ctx, "error", provider_down=isinstance(exc, ProviderUnavailable))


async def keep_as_is(ctx: AppContext, msg: IncomingMessage, down: Down, *, head: str | None = None) -> int:
    """A message while the model is out (his or another person's): kept as is, undated (the parse's fallback, as
    in the owner's topics), with a receipt that says so (head, else the usual line) and «Не то»; nothing kept: what
    the model's absence means. When the parse itself read it (a 400 of the chat call), the receipt is the usual one."""
    # a limit is refused by the facade before any request; a provider that is out would be asked once more by the parse
    with parse.model_down("pools" if down.reason == "pools" else "error") if down.provider_down else nullcontext():
        rec = await capture.record(ctx, msg, capture.DEFAULT_ROLE, msg.text)
    as_is = all(i.meta.get("fallback") for i in rec.created)
    if head is None and as_is:
        head = (KEPT_AS_IS_OWNER if ctx.forum else KEPT_AS_IS).format(why=down.why)
    receipt_id = await capture.send_receipt(ctx, msg, rec, topic=capture.DEFAULT_ROLE, head=head)
    if receipt_id is not None:
        return receipt_id
    return await ctx.tg.send(down, thread_id=msg.thread_id, reply_to=msg.msg_id, chat_id=msg.chat_id)


# «я сделал • пр матан … ⏎ и добавь сдать дз матан»: a deed he calls done is never «🔁 moved» to the new day
DONE_WORD_RE = re.compile(r"\b(?:сделал|сделала|сдал|сдала|закрыл|закрыла|закрой|закрыть|готово|выполнил|выполнила)\b")
# the parts of a message: lines, «, »/«. »/«; », and «и добавь …»; «24.11» stays whole
_PART_RE = re.compile(r"\n+|[,.;](?:\s+|$)|\s+(?:и|а|ещё|еще)\s+(?=добав|запиш|внес|постав)")


def said_done(text: str, item: Item) -> bool:
    """A part of the message has «сделал / сдал / закрой / готово» and names the item: its title quoted as is, or
    all its words (the receipt would offer to move a deed he has just reported done). «сдал дз по матану, коллок
    через 2 недели» names no «клк по матану» done: its button stays."""
    title = item.title.lower().replace("ё", "е")
    for part in _PART_RE.split(text.lower().replace("ё", "е")):
        if DONE_WORD_RE.search(part) and (title in part or chat_actions.drop.covers(title, part)):
            return True
    return False


def _left(lines: list[str]) -> str:
    """The first of the lines not recorded and how many more there are: a long paste must fit into one message."""
    first = "; ".join(clip(x, capture.TITLE_CHARS, squash=True) for x in lines[:LEFT_LINES])
    more = f" и ещё {len(lines) - LEFT_LINES}" if len(lines) > LEFT_LINES else ""
    return LINE_NOT_RECORDED.format(lines=escape(first), more=more)


async def _record(ctx: AppContext, msg: IncomingMessage, wanted: capture.Wanted, html: str, *,
                  beside: bool = False) -> int:
    """News: maybe — the answer with «📌 В план»; yes — written now, the answer (if he also asked something) and
    the receipt of what was really created. Always in the chat the message came from, never a plan topic.
    beside: another request of the same message has its reply already."""
    where = {"thread_id": msg.thread_id, "reply_to": msg.msg_id, "chat_id": msg.chat_id}
    if wanted.mode == "maybe":
        return await capture.offer(ctx, msg, wanted, html)
    rec = await capture.record(ctx, msg, wanted.topic, wanted.lines)
    answer_id = await ctx.tg.send(html, **where) if html else None
    moves = [await chat_actions.move_button(ctx, i, wanted.topic) for i in capture.strays(rec.kept, wanted.topic)]
    same = [await chat_actions.drop.same_button(ctx, new, old)  # «коллок» news of «клк по матану»
            for new, old in await chat_actions.drop.same_items(ctx, rec.created) if not said_done(msg.text, old)]
    left = _left(rec.skipped) if guards.skipped_line(rec.skipped) else ""
    receipt_id = await capture.send_receipt(ctx, msg, rec, topic=wanted.topic, lines=wanted.lines,
                                            extra=[*moves, *same], left=left)
    if receipt_id is not None:  # with an answer too: the next turn must know where it went
        receipt = capture.receipt_text(ctx, rec.created, rec.kept, topic=wanted.topic if moves else None,
                                       shorts=await subjects.shorts(ctx))
        told = f"{receipt}\n{left}".strip()
        await _remember(ctx, msg.chat_id, msg.thread_id, "assistant", re.sub(r"<[^>]+>", "", told))
    if receipt_id is None and left and (beside or answer_id is not None):  # which of his requests was missed
        await _remember(ctx, msg.chat_id, msg.thread_id, "assistant", _plain(left))
        return await ctx.tg.send(left, **where)
    if receipt_id is None and answer_id is None and not rec.created and not rec.consumed:
        return await ctx.tg.send(NOTHING_RECORDED if ctx.forum else NOTHING_RECORDED_PERSON, **where)
    return receipt_id or answer_id or msg.msg_id
