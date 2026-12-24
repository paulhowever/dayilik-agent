"""/why: a trace told in short Russian, for a person."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time
from html import escape
from typing import Any

from planner.llm.base import Call
from planner.repo.journal import JournalEntry
from planner.services.trace import Trace

NOTHING_YET = "Пока нечего объяснить: помню сообщения только за последние сутки и только до перезапуска."
NOT_KEPT = ("Как я обработал это сообщение, уже не помню: держу только последние, не дольше суток и только до "
            "перезапуска.")
LINE = 200  # characters of a quoted text
LIMIT = 4096  # Telegram's message, in UTF-16 units of the text after the markup
LEFT = "…дальше не поместилось строк: {}."
TITLE = "Как я это обработал"
ACTIONS = {"move": "перенести", "drop": "убрать из плана", "done": "отметить сделанным", "remember": "запомнить",
           "setting": "поменять настройку", "rename": "переименовать", "skip": "пропустить один раз",
           "hide_lessons": "скрыть пары", "share": "отправить группе"}
TYPES = {"event": "встреча", "deadline": "срок", "task": "задача", "note": "заметка"}
WRITTEN = {"done": "закрыл", "dropped": "убрал из плана"}  # an item's new status


def short(value: object) -> str:
    """A value as one line: a day as 21.10, a text cut to LINE, nothing as «—»."""
    if value is None or value == "":
        return "—"
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return f"{value:%d.%m}"
    if isinstance(value, time):
        return f"{value:%H:%M}"
    said = " / ".join(line.strip() for line in str(value).splitlines() if line.strip())
    return said if len(said) <= LINE else said[:LINE - 1] + "…"


def full(value: object) -> str:
    """A day with its year: a guard of the year takes 15.10.2025 for a day, and «15.10» would read as the right one."""
    return f"{value:%d.%m.%Y}" if isinstance(value, date) else short(value)


def _skipped(lines: list[str]) -> str:
    if len(lines) == 1:
        return f"модель не увидела дела в строке «{short(lines[0])}»: она не записана"
    return f"модель не увидела дел в строках «{short('; '.join(lines))}»: они не записаны"


# The guard's name → what the code did, of what the guard was given (`a`) and gave back (`r`)
GUARDS: dict[str, Callable[[tuple[Any, ...], Any], str]] = {
    "title_in_his_words": lambda a, r: f"название вернул к твоим словам: «{short(a[0])}» → «{short(r)}»",
    "header_day": lambda a, r: f"день взял из заголовка списка: {short(a[0])} → {short(r)}",
    "writing_day": lambda a, r: f"убрал давний день, которого в строке нет: {full(a[0])}",
    "last_year": lambda a, r: f"дата была в прошлом: {full(a[0])} → {short(r)}",
    "sending_time": lambda a, r: f"убрал время {short(a[0])}: это минута, когда ты писал",
    "unnamed_today": lambda a, r: "убрал сегодняшний день: ты его не называл",
    "week_is_no_day": lambda a, r: f"«на этой неделе» — не день, убрал {short(a[0])}",
    "type_he_said": lambda a, r: f"тип взял из твоих слов: {TYPES.get(a[0], a[0])} → {TYPES.get(r, r)}",
    "raw_deadline": lambda a, r: f"название заменил: «{short(a[0])}» → «{short(r)}»",
    "hedged_deed": lambda a, r: "модель сомневалась, а это дело на названный день: не стал переспрашивать",
    "claims_deed": lambda a, r: f"модель написала «{short(a[0])}», а ничего не сделано: эту фразу убрал",
    "unlike_the_plan": lambda a, r: (f"модель ответила «{short(a[0])}», а план остался как был: ответ не убрал, а "
                                     "дописал под ним, что план не менял"),
    "kept_fact": lambda a, r: "модель пропустила «запомни»: предложил запомнить сам",
    "second_request": lambda a, r: "в сообщении было два дела: второе не записал и сказал об этом",
    "news_of_a_move": lambda a, r: "это не новое дело, а перенос старого: предложил перенос",
    "news_twin": lambda a, r: f"это то же дело, что в действии, второй раз не записал: «{short(a[0])}»",
    "note_in_his_words": lambda a, r: "заметку сохранил твоими словами целиком",
    "item_twice": lambda a, r: "модель дала одно дело дважды: оставил одно",
    "piece_of_a_deed": lambda a, r: f"«{short(a[0])}» — кусок другого дела, а не отдельное",
    "lost_line": lambda a, r: "модель пропустила строку: записал её как есть",
    "skipped_line": lambda a, r: _skipped(list(a[0])),
}


def _proposed(answer: dict[str, Any]) -> str:
    """The chat model's typed fields as words."""
    parts = []
    kind = str(answer.get("action") or "none")
    if kind != "none":
        parts.append(f"{ACTIONS.get(kind, kind)} ({short(answer.get('action_arg'))})")
    capture = answer.get("capture")
    if capture in ("yes", "maybe"):
        verb = "записать в план" if capture == "yes" else "может быть, записать в план"
        parts.append(f"{verb} «{short(answer.get('capture_lines'))}»")
    if refs := answer.get("refs"):
        parts.append(f"показать пункты плана ({len(refs)})")
    if str(answer.get("tool") or "none") != "none":
        parts.append("поискать в истории")
    if not parts:
        parts.append(f"ответить словами «{short(answer.get('text'))}»")
    return "; ".join(parts)


def _parsed(item: dict[str, Any], year: int) -> str:
    day = item.get("date")
    try:
        read = date.fromisoformat(day) if day else None
        day = (short(read) if read.year == year else full(read)) if read else None
    except ValueError:  # a broken date of the model: said as it came
        day = short(day)
    when = f"{day} {item.get('start_time') or ''}".strip() if day else "без даты"
    return f"«{short(item.get('title'))}» — {TYPES.get(str(item.get('type')), 'дело')}, {when}"


def _calls(calls: list[Call], year: int) -> list[str]:
    lines = []
    for call in calls:
        if call.answer is None:
            lines.append("Модель не ответила.")
        elif call.task == "assistant":
            lines.append(f"Модель предложила: {_proposed(call.answer)}.")
        elif call.task == "parse":
            items = [_parsed(i, year) for i in call.answer.get("items") or [] if isinstance(i, dict)]
            lines += [f"Модель прочитала: {'; '.join(items)}."] if items else []
    return lines


def _day(snapshot: dict[str, Any]) -> str:
    start = snapshot.get("start_at")
    if not start:
        return "без даты"
    at = datetime.fromisoformat(start)
    return short(at) if snapshot.get("all_day") else f"{short(at)} {at:%H:%M}"


def _row(row: JournalEntry) -> str:
    before, after = row.before, row.after
    if after is None:
        return f"Изменил: {row.action}."
    if "title" not in after:  # a setting
        return f"Поменял настройку {after.get('key')}."
    title = f"«{short(after['title'])}»"
    if row.action == "undo":  # the row holds what it restored, not what was before
        became = WRITTEN.get(str(after.get("status")))
        return f"Отменил прошлое изменение: {title}" + (f", {became}." if became else ".")
    if before is None:
        return f"Записал: {title}" + (f", {_day(after)}." if after.get("start_at") else ".")
    changed = []
    if before.get("title") != after.get("title"):
        changed.append(f"было «{short(before.get('title'))}»")
    if _day(before) != _day(after):
        changed.append(f"{_day(before)} → {_day(after)}")
    if before.get("status") != after.get("status"):
        changed.append(WRITTEN.get(str(after.get("status")), f"статус {after.get('status')}"))
    if before.get("topic") != after.get("topic"):
        changed.append(f"тема {before.get('topic')} → {after.get('topic')}")
    return f"Изменил {title}" + (f": {', '.join(changed)}." if changed else ".")


def _model(calls: list[Call]) -> str:
    names = dict.fromkeys(str(c.usage.get("model") or c.provider) for c in calls)
    tokens = sum(int(c.usage.get("prompt") or 0) + int(c.usage.get("completion") or 0) for c in calls)
    spent = f", токенов {tokens}" if tokens else ""
    return f"Модель: {', '.join(names)} · запросов {len(calls)}, {sum(c.ms for c in calls) / 1000:.1f} с{spent}."


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _fit(lines: list[str], room: int) -> list[str]:
    """The lines while they fit in `room` units, a line break each. The first that does not is cut to what is left
    (one line can be longer than a message), and a last line says how many are not there whole. The lines are plain
    text still: a cut cannot fall inside a tag or an entity."""
    if sum(_units(line) + 1 for line in lines) <= room:
        return lines
    room -= _units(LEFT.format(len(lines))) + 1
    shown: list[str] = []
    for line in lines:
        if _units(line) + 1 > room:
            break
        shown.append(line)
        room -= _units(line) + 1
    left = sum(1 for line in lines[len(shown):] if line)
    cut = lines[len(shown)][:max(room - 2, 0)]  # 2: «…» and the line break
    while cut and _units(cut) > room - 2:  # a character outside the basic plane counts twice
        cut = cut[:-1]
    if cut:
        shown.append(f"{cut}…")
    return [*shown, LEFT.format(left)]


def told(trace: Trace) -> str:
    """HTML for Telegram."""
    lines = [f"Ты написал: «{short(trace.said)}»", ""]
    lines += _calls(trace.calls, trace.at.year) if trace.calls else ["Без модели: это разобрал код."]
    fixed = []
    for name, given, back in trace.fired:
        said = GUARDS.get(name)
        fixed.append(f"Код поправил: {said(given, back) if said else f'проверка {name} не пропустила ответ модели'}.")
    lines += dict.fromkeys(fixed)  # two items with the same wrong day: one line
    lines += [f"Спросил кнопкой: «{short(s.text)}»" for s in trace.asked()]
    lines += [f"Ты нажал «{label}»." for label in trace.pressed]
    lines += [_row(row) for row in trace.rows] or ["План не менял."]
    lines += [f"Ответил: «{short(text)}»" for text in trace.replies()]
    if trace.calls:
        lines += ["", _model(trace.calls)]
    when = f" · {trace.at:%H:%M}"
    lines = _fit(lines, LIMIT - _units(TITLE + when))
    return "\n".join([f"<b>{TITLE}</b>{when}", *(escape(line, quote=False) for line in lines)])
