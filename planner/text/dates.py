"""Russian date formatting and parsing for cards, buttons and weekly plans."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

WEEKDAY_SHORT = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
WEEKDAY_NAMES = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
WEEKDAY_UPPER = ("ПОНЕДЕЛЬНИК", "ВТОРНИК", "СРЕДА", "ЧЕТВЕРГ", "ПЯТНИЦА", "СУББОТА", "ВОСКРЕСЕНЬЕ")
WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MONTH_SHORT = ("янв", "февр", "марта", "апр", "мая", "июня", "июля", "авг", "сент", "окт", "нояб", "дек")
MONTH_NAMES = ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь", "Октябрь",
               "Ноябрь", "Декабрь")
MONTH_LOWER = tuple(m.lower() for m in MONTH_NAMES)  # «в ноябрь переходит»
MONTH_IN = ("январе", "феврале", "марте", "апреле", "мае", "июне", "июле", "августе", "сентябре", "октябре",
            "ноябре", "декабре")  # «больше, чем в октябре»
MONTH_OF = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
            "ноября", "декабря")  # «1 ноября»

_WEEKDAY_WORDS = {  # «среда», «в среду», «до среды», «к среде», «по средам»
    "пн": 0, "понедельник": 0, "пон": 0, "понедельника": 0, "понедельникам": 0, "понедельнику": 0, "понедельнике": 0,
    "вт": 1, "вторник": 1, "вторника": 1, "вторникам": 1, "вторнику": 1, "вторнике": 1,
    "ср": 2, "среда": 2, "среду": 2, "среды": 2, "средам": 2, "среде": 2,
    "чт": 3, "четверг": 3, "четверга": 3, "четвергам": 3, "четвергу": 3, "четверге": 3,
    "пт": 4, "пятница": 4, "пятницу": 4, "пятницы": 4, "пятницам": 4, "пятнице": 4,
    "сб": 5, "суббота": 5, "субботу": 5, "субботы": 5, "субботам": 5, "субботе": 5,
    "вс": 6, "воскресенье": 6, "вскр": 6, "воскресенья": 6, "воскресеньям": 6, "воскресенью": 6,
}
_MONTH_STEMS = (
    ("янв", 1), ("фев", 2), ("мар", 3), ("апр", 4), ("мая", 5), ("май", 5), ("июн", 6), ("июл", 7),
    ("авг", 8), ("сен", 9), ("окт", 10), ("ноя", 11), ("дек", 12),
)


def weekday_index(word: str) -> int | None:
    w = word.strip().lower().rstrip(".").removeprefix("по ")
    if w in _WEEKDAY_WORDS:
        return _WEEKDAY_WORDS[w]
    if w in WEEKDAY_KEYS:
        return WEEKDAY_KEYS.index(w)
    return None


def month_index(word: str) -> int | None:
    w = word.strip().lower()
    for stem, num in _MONTH_STEMS:
        if w.startswith(stem):
            return num
    return None


def week_monday(day: date) -> date:
    """The Monday of the week the day falls in."""
    return day - timedelta(days=day.weekday())


def plan_week_monday(msg_day: date) -> date:
    """Weekly plans name days without dates: a plan written on Sat/Sun is for next week."""
    monday = week_monday(msg_day)
    if msg_day.weekday() >= 5:
        monday += timedelta(days=7)
    return monday


def plan_day_date(weekday: int, msg_day: date) -> date:
    return plan_week_monday(msg_day) + timedelta(days=weekday)


def nearest_future(month: int, day: int, today: date) -> date | None:
    """A date without a year means the nearest one that is not in the past."""
    for year in (today.year, today.year + 1, today.year + 2):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= today:
            return candidate
    return None


def fmt_day(d: date | datetime, today: date | None = None) -> str:
    """'пн, 9 нояб' (year added when it differs from today's)."""
    if isinstance(d, datetime):
        d = d.date()
    text = f"{WEEKDAY_SHORT[d.weekday()]}, {d.day} {MONTH_SHORT[d.month - 1]}"
    if today is not None and d.year != today.year:
        text += f" {d.year}"
    return text


def fmt_when(start: datetime | None, end: datetime | None, all_day: bool, today: date | None = None) -> str:
    if start is None:
        return "без даты"
    if all_day:
        if end is not None and end.date() != start.date():
            return f"{fmt_day(start, today)} – {fmt_day(end, today)}, весь день"
        return f"{fmt_day(start, today)}, весь день"
    text = f"{fmt_day(start, today)}, {start:%H:%M}"
    if end is not None:
        if end.date() == start.date():
            text += f"–{end:%H:%M}"
        else:
            text += f" – {fmt_day(end, today)}, {end:%H:%M}"
    return text


def calendar_table(start: date, days: int = 21) -> str:
    """Lines like 'пн 19.10.2026' — given to the LLM so it never has to compute weekdays itself."""
    return "\n".join(
        f"{WEEKDAY_SHORT[d.weekday()]} {d:%d.%m.%Y}" for d in (start + timedelta(days=i) for i in range(days))
    )


def calendar_block(week_start: date) -> list[str]:
    """The «Календарь:» heading and the 35-day table, as the prompts give them to the model."""
    return ["Календарь:", calendar_table(week_start, 35)]


def message_stamp(local: datetime) -> str:
    """The prompt line that tells the model when a message was written."""
    return (f"Дата и время сообщения: {local:%Y-%m-%d %H:%M}, {WEEKDAY_SHORT[local.weekday()]}. "
            "Часовой пояс Europe/Moscow.")


@dataclass(frozen=True)
class TimeInput:
    start: time | None
    end: time | None
    all_day: bool = False


_TIME = r"(\d{1,2})(?:[:.](\d{2}))?"
_RANGE_RE = re.compile(rf"^(?:с\s*)?{_TIME}\s*(?:[-–—]|до)\s*{_TIME}$")
_SINGLE_RE = re.compile(rf"^(?:в\s*)?{_TIME}$")


def _mk_time(h: str, m: str | None) -> time | None:
    hour, minute = int(h), int(m or 0)
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def parse_time_input(text: str) -> TimeInput | None:
    t = text.strip().lower()
    if t in {"весь день", "целый день", "без времени"}:
        return TimeInput(None, None, all_day=True)
    m = _RANGE_RE.match(t)
    if m:
        start, end = _mk_time(m[1], m[2]), _mk_time(m[3], m[4])
        if start and end and end > start:
            return TimeInput(start, end)
        return None
    m = _SINGLE_RE.match(t)
    if m:
        start = _mk_time(m[1], m[2])
        return TimeInput(start, None) if start else None
    return None


_NUMERIC_DATE_RE = re.compile(r"^(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?$")
_WORD_DATE_RE = re.compile(r"^(\d{1,2})\s+([а-яё]+)\.?(?:\s+(\d{4}))?$")
_PLUS_RE = re.compile(r"^(?:\+|через\s+)(\d{1,3})(?:\s*(?:дн|день|дня|дней|d))?\.?$")


def parse_date_input(text: str, today: date, *, ahead: bool = False) -> date | None:
    """The day in a short answer. ahead: a date being set (a move, a reply to a card or a receipt) — today's weekday
    is the next one («на пятницу» on a Friday is a week on); without it «пт» on a Friday is today (/day пт)."""
    t = re.sub(r"\s+", " ", text.strip().lower())
    t = t.removeprefix("в ").removeprefix("во ").removeprefix("на ")
    if t == "сегодня":
        return today
    if t == "завтра":
        return today + timedelta(days=1)
    if t == "послезавтра":
        return today + timedelta(days=2)
    m = _PLUS_RE.match(t)
    if m:
        return today + timedelta(days=int(m[1]))
    wd = weekday_index(t)
    if wd is not None:
        return today + timedelta(days=(wd - today.weekday()) % 7 or (7 if ahead else 0))
    m = _NUMERIC_DATE_RE.match(t)
    if m:
        day, month = int(m[1]), int(m[2])
        if m[3]:
            year = int(m[3])
            year = year + 2000 if year < 100 else year
            try:
                return date(year, month, day)
            except ValueError:
                return None
        return nearest_future(month, day, today) if 1 <= month <= 12 else None
    m = _WORD_DATE_RE.match(t)
    if m:
        month = month_index(m[2])
        if month is None:
            return None
        if m[3]:
            try:
                return date(int(m[3]), month, int(m[1]))
            except ValueError:
                return None
        return nearest_future(month, int(m[1]), today)
    return None


_YEAR_RE = re.compile(r"\b20\d{2}\b|\b\d{1,2}\.\d{1,2}\.\d{2,4}\b")
# «3.5 years», «2.5 года», «1.5 часа», «2.5x»: a decimal with a unit is an amount, not 3 May.
_AMOUNT_UNIT = (r"(?!\s*(?:years?|yrs?|months?|hours?|hrs?|times|лет|год[аы]?|месяц\w*|мес|час\w*|ч|мин\w*|"
                r"раз[а]?|недел\w*|тыс\w*|млн|млрд|k|m|kg|кг|км|km|gb|гб)(?![\w])|\s*[x×%])")
_TEXT_NUM_DATE_RE = re.compile(r"(?<![\d.:])(\d{1,2})[./](\d{1,2})(?:[./]\d{2,4})?(?![\d:])" + _AMOUNT_UNIT,
                               re.IGNORECASE)
_TEXT_WORD_DATE_RE = re.compile(
    r"(?<!\d)\d{1,2}\s+(?:январ\w*|янв|феврал\w*|фев|март\w*|мар|апрел\w*|апр|ма[йя]|июн\w*|июл\w*|август\w*|авг|"
    r"сентябр\w*|сент?|октябр\w*|окт|ноябр\w*|нояб?|декабр\w*|дек)(?![а-яё])",
    re.IGNORECASE,
)


_SPACED_TIME_RE = re.compile(r"(?<=[-–—] )(\d{1,2}) (\d{2})(?![\d:.])|(?<=\bв )(\d{1,2}) (\d{2})(?![\d:.])"
                             r"|(?<=\bк )(\d{1,2}) (\d{2})(?![\d:.])|(?<=\bдо )(\d{1,2}) (\d{2})(?![\d:.])"
                             r"|(?<=\bс )(\d{1,2}) (\d{2})(?![\d:.])")
_TRAILING_TIME_RE = re.compile(r"\s*(?:[-–—]\s*)?(?:(?:в|к|на|до)\s+)?\d{1,2}[: ]\d{2}\s*$")


def normalize_times(text: str) -> str:
    """«созвон - 11 00», «с 11 30 до 15 00» -> «… 11:00», «с 11:30 до 15:00» (only after a dash or a preposition)."""
    def fix(m: re.Match) -> str:
        h, mi = next((g for g in zip(m.groups()[::2], m.groups()[1::2], strict=False) if g[0]), (None, None))
        return f"{int(h)}:{mi}" if h and int(h) < 24 and int(mi) < 60 else m.group(0)

    return _SPACED_TIME_RE.sub(fix, text)


def strip_trailing_time(title: str) -> str:
    """'созвон - 11:00' -> 'созвон' once the time lives in start_at."""
    cleaned = _TRAILING_TIME_RE.sub("", title).strip(" -–—")
    return cleaned or title


def has_explicit_date(text: str) -> bool:
    """'9.11', '21.10.2026', '9 нояб' — but not '15.30', 'лаба 3' or '2 пары'."""
    if _TEXT_WORD_DATE_RE.search(text):
        return True
    return any(1 <= int(m[1]) <= 31 and 1 <= int(m[2]) <= 12 for m in _TEXT_NUM_DATE_RE.finditer(text))


def roll_forward_if_past(d: date, msg_day: date, source_text: str) -> date:
    """Guard against an LLM picking last year's date: without an explicit year, a date more than a
    week before the message moves to its nearest future occurrence."""
    if _YEAR_RE.search(source_text):
        return d
    if (msg_day - d).days > 7:
        return nearest_future(d.month, d.day, msg_day) or d
    return d
