"""The claim contract: what the bot says matches what is in the base.

The class of bug it catches: a reply that claims a change with nothing in the base, or says «nothing to change» while
what was asked for is not so. A new claim word does not close the class; this checks it on every step of a scenario
(Live.step, the replays):


- R1 a change claim («✅ перенёс», «📌 …», «убрал», a receipt redrawn) ⇒ a new journal row of that verb's action on
  the item the text names, its before ≠ after (a setting or a reminder claim: that table changed);
- R2 a no-op claim («Уже так», «и так …», «ничего не менял») ⇒ nothing changed, and what he named — a day, a
  time, a topic, «без даты» — holds for that item, by a reader of his text here, not the bot's parser;
- R3 a proposal («Перенести?», «Закрыть?», «На какое число») ⇒ nothing changes until «Да»;
- R5 a change ⇒ at least one message, edit, toast or reaction (👌 on a pin counts).

R4 (the model's own words claim a deed) is R1 on its text: a model answer with no action changes nothing, so any
change claim in it fails R1. A line is the class REGISTRY gives the code's own text it is (tests/test_claim_registry.py
keeps every claim text of planner/ listed), else a broad lexicon's (a false alarm costs a test review, a miss a lie to
the owner): refusal first, then a proposal, then a no-op, then a change.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html import unescape
from typing import Any

CHANGE, NOOP, PROPOSAL, REFUSAL = "CHANGE", "NOOP", "PROPOSAL", "REFUSAL"

# --- what the bot showed -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Shown:
    """One thing the owner saw: a send, an edit (before: the message's text until then), a toast, a reaction.
    Texts are plain (tags stripped)."""

    kind: str  # send | edit | toast | react
    text: str
    msg_id: int | None = None
    before: str | None = None

    @property
    def line(self) -> str:
        return {"send": "", "edit": "✎ ", "toast": "toast: ", "react": "react "}[self.kind] + self.text

    @property
    def new(self) -> list[str]:
        """The lines this showed for the first time: an edit's lines its message did not have before."""
        lines = [x for x in self.text.splitlines() if x.strip()]
        if self.kind != "edit" or self.before is None:
            return lines
        old = set(self.before.splitlines())
        return [x for x in lines if x not in old]

    @property
    def same(self) -> bool:
        """An edit to the very text the message already had: it looks as if something worked."""
        return self.kind == "edit" and self.before is not None and self.before.strip() == self.text.strip()


# --- the lexicon ---------------------------------------------------------------------------------------------

_I = re.I
_NOT = r"(?<!не )(?<!ни )(?<!бы )"
REFUSAL_RE = re.compile(r"^\W*(?:не (?:нашёл|нашел|понял|умею|могу|делал)|этого я не делал|модель сейчас|хм, модель"
                        r"|на сегодня лимит|лимит модели|у gigachat кончились|не успел)|не трогаю", _I)
PROPOSAL_RE = re.compile(r"\?\s*$|^\W*(?:перенести|закрыть|убрать из плана|сделать|отметить стадию|отменить|"
                         r"записать в план)\?|^\W*на какое число|^🔁 это", _I)
NOOP_RE = re.compile(r"^\W*уже\b|\bи так\b|ничего не (?:мен|делаю)|^\W*ок, ничего|"
                     r"\bплан\b[^.,:;]*\bне менял", _I)
CLOSED_RE = re.compile(r"убра|удал|снят|закрыт|отмен", _I)  # a no-op about an item no longer in the plan

# A change claim's verb → the journal actions that make it true; None: any row on the named item; "settings" /
# "reminders": that table must change instead. Past, passive and first-person forms only: an infinitive or an
# imperative («перенести», «перенеси», «удали») and a noun («изменения», «закрытие») claim nothing.
MOVE_ACTIONS = frozenset({"move", "set_date", "set_time", "postpone", "update", "edit"})
_P = r"н?(?:[оаы]|ы[йем]|ая|ое|ую|ого|ом|ой)?\b"  # a participle's ending: «перенесено», «обновлён», «добавленный»
_VERBS: tuple[tuple[str, frozenset[str] | str | None], ...] = (
    (r"перен[её]с(?:ла|ли|ло)?\b|перенес[её]н" + _P + r"|передвину(?:л|ла|ли)\b|передвинут" + _P + r"|"
     r"сдвину(?:л|ла|ли)\b|сдвинут" + _P + r"|постави(?:л|ла|ли)\b|поставлен" + _P + r"|переставил\w*|"
     r"переложи(?:л|ла|ли)\b|переложен" + _P + r"|перемести(?:л|ла|ли)\b|перемещ[её]н" + _P + r"|переношу|"
     r"перекладываю|перенесу|переложу|перемещу|поставлю", MOVE_ACTIONS),
    (r"закры(?:л|ла|ли|ло)\b|закрыт" + _P + r"|закрою|закрываю|сделано|сделал(?:а|и)?\b|выполнен" + _P + r"|"
     r"отмечен" + _P + r"|отмети(?:л|ла|ли)\b|стадия:", frozenset({"done", "stage"})),
    (r"убра(?:л|ла|ли|ло)\b|убран" + _P + r"|удали(?:л|ла|ли)\b|удал[её]н" + _P + r"|удалю|удаляю|уберу|убираю|"
     r"откати(?:л|ла|ли)\b|снял(?:а|и)?\b|снят" + _P + r"|🗑|↩️", frozenset({"drop", "reject", "undo", "edit"})),
    (r"записа(?:л|ла|ли)\b|записан" + _P + r"|добави(?:л|ла|ли)\b|добавлен" + _P + r"|добавлю|добавляю|запишу|"
     r"записываю|допишу|дописываю|дописа(?:л|ла)\b|дописан" + _P + r"|внес(?:ла|ли)\b|внес[её]н" + _P + r"|внёс|"
     r"внесу|вношу|созда(?:л|ла)\b|создан" + _P, frozenset({"create", "accept", "reopen", "update", "edit"})),
    (r"запомни(?:л|ла)\b|запомню|запоминаю|скрываю|скрою|скры(?:л|ла|ли)\b|ссылка для", "settings"),
    (r"сохрани(?:л|ла)\b|сохран[её]н" + _P + r"|сохраню|измени(?:л|ла)\b|измен[её]н" + _P + r"|поменя(?:л|ла)\b|"
     r"поменяю|\bменяю|обнови(?:л|ла)\b|обновл[её]н" + _P + r"|обновлю|исправи(?:л|ла)\b|исправлен" + _P + r"|"
     r"исправлю|поправи(?:л|ла)\b|подправи(?:л|ла)\b|отредактирова(?:л|ла)\b|отредактирован" + _P + r"|"
     r"отредачи(?:л|ла)\b|дополни(?:л|ла)\b|дополнен" + _P, None),
    (r"напомню|напомнит|отложено на", "reminders"),
    (r"^\W*📌|^\W*📝|📚|закину(?:л|ла|ли)\b|\bкину(?:л|ла|ли)\b|положи(?:л|ла|ли)\b|^\W*теперь\b.*\b(?:в|на|во)\b|"
     r"\bготово\b|\bпринято\b|принял(?:а)?\b|отмени(?:л|ла)\b|отмен[её]н" + _P + r"|✅", None),
)
VERB_RES = tuple((re.compile(_NOT + r"(?:" + pattern + r")", _I), actions) for pattern, actions in _VERBS)
_QUOTED_RE = re.compile(r"«[^»]*»")
_TAG_RE = re.compile(r"<[^>]+>")


def _bare(line: str) -> str:
    """The line without the plan's own words in «quotes» (a title, his phrase): «☑️ уже в плане: «…»»."""
    return _QUOTED_RE.sub("«»", line)


def verbs(line: str) -> list[frozenset[str] | str | None]:
    """The change verbs a line uses, as what makes each true."""
    bare = _bare(line)
    return [actions for rx, actions in VERB_RES if rx.search(bare)]


def lexicon(line: str) -> str | None:
    """The lexicon's class of a line: refusal first, then a proposal, then a no-op, then a change."""
    bare = _bare(line).strip()
    if not bare:
        return None
    if REFUSAL_RE.search(bare):
        return REFUSAL
    if PROPOSAL_RE.search(bare):
        return PROPOSAL
    if "✅" in bare:
        return CHANGE
    if NOOP_RE.search(bare):
        return NOOP
    return CHANGE if verbs(bare) else None


def classify(line: str) -> str | None:
    """CHANGE / NOOP / PROPOSAL / REFUSAL, or None (an answer, a list, a hint): the class REGISTRY gives the code's
    own text the line is, else the lexicon's."""
    stripped = line.strip()
    for rx, cls in _registered():
        if rx.fullmatch(stripped):
            return cls
    return lexicon(line)


# --- the registry: each claim text of planner/ and its class (tests/test_claim_registry.py keeps it whole) ------

KEY_CHARS = 90


def key(template: str) -> str:
    """A literal of planner/ as REGISTRY names it: «{}» for each field of an f-string, cut at KEY_CHARS."""
    return template if len(template) <= KEY_CHARS else template[:KEY_CHARS] + "…"


def _lines(template: str) -> list[str]:
    return [x.strip() for x in unescape(_TAG_RE.sub("", template)).splitlines() if x.strip()]


def flagged(template: str) -> str | None:
    """The class the lexicon gives a literal of planner/ when one of its lines reads as a change or a no-op."""
    return next((cls for x in _lines(template) if (cls := lexicon(x)) in (CHANGE, NOOP)), None)


def _registered() -> list[tuple[re.Pattern[str], str]]:
    """The claim lines of each REGISTRY text as a pattern over a shown line (a field is anything), longest first.
    IGNORED texts get none: a model that says «Готово» (a button's label there) is still read by the lexicon."""
    if not _PATTERNS:
        for template, cls in sorted(REGISTRY.items(), key=lambda kv: -len(kv[0])):
            for x in _lines(template.removesuffix("…")):
                parts = _FIELD_RE.split(x)
                if lexicon(x) in (CHANGE, NOOP) and sum(len(p.strip()) for p in parts) >= 5:
                    _PATTERNS.append((re.compile(".*".join(re.escape(p) for p in parts), re.S), cls))
    return _PATTERNS


_FIELD_RE = re.compile(r"\{\w*\}")  # «{}» of an f-string, «{t}» of a str.format template
_PATTERNS: list[tuple[re.Pattern[str], str]] = []

REGISTRY: dict[str, str] = {
    # planner/webapp/server.py: ✕ of a pair on a list changed since — nothing saved, the screen shows the list as it is
    "Уже поменялось — показал как сейчас": REFUSAL,
    # planner/cal/feed.py: «/calendar off» with no feed on — nothing to drop, said so
    "Календарь и так выключен. Включить — /calendar.": NOOP,
    # planner/cal/feed.py: the guide; it promises what the subscription does, nothing done by the bot yet
    "Твой календарь: дела с датой, сроки и пары сами появятся в календаре телефона. Только чтен…": PROPOSAL,
    # the mycal feature: the link was read and kept (connect returns it only after kv.set)
    "Подключил свой календарь: {count} на две недели.{nearest} Ссылку из чата удалил. Отключить…": CHANGE,
    "Календарь не открылся. Проверь, что скопировал закрытый адрес целиком, и пришли ещё раз. С…": REFUSAL,
    # the Mini App's «Календарь»: the same refusal without the chat's «deleted» clause
    "Календарь не открылся. Проверь, что скопировал закрытый адрес целиком.": REFUSAL,
    "Ссылка на календарь секретная — удалил её отсюда. Пришли её мне в личку.": CHANGE,  # the link deleted in a group
    "Календарь и так не подключён. Подключить — пришли закрытую ссылку iCal.": NOOP,
    "Свой календарь перестал открываться сутки назад — встречи из плана убрал. Пришли ссылку за…": CHANGE,
    # the forum feature: the group setup; «Готово» only after the move returned, the way back the same
    "Готово: в группе «{title}» темы {names}. План — в «Плане», закреплю его сам. Пиши в «Бот» …": CHANGE,
    "Ты и так в личке. Разложить по темам в группе — «сделай беседу».": NOOP,
    "Меня убрали из группы — живу снова тут, в личке. Дела на месте.": CHANGE,
    "Секунду, ещё переношу. Повтори через минуту.": NOOP,
    # the forum feature: a deleted topic made again on his «Создать заново», said after Telegram made it
    "Создал тему «{name}» заново.": CHANGE,
    # planner/services/tickets.py: his /bug is written to his folder whatever happens to the card
    "Записал (тикет {n}): у владельца тихие часы, передам утром.": CHANGE,
    "Записал (тикет {n}), владельцу передам чуть позже.": CHANGE,
    # planner/bot/handlers_access.py
    "удаляю…": CHANGE,
    # planner/bot/handlers_cards.py
    "Принято": CHANGE,
    "Отмечено": CHANGE,
    "Переношу на завтра": CHANGE,
    "Перенёс на завтра": CHANGE,
    "Откатил": CHANGE,
    # planner/features/study/__init__.py: the owner's toast, st:on on a /users row (study_group in the guest's base)
    "добавил": CHANGE,
    "✅ включено": CHANGE,  # the owner's «Дать» on a guest's request card
    "Запрос уже снят.": NOOP,  # a cancelled or answered request, nothing turned
    "Уже включено.": NOOP,  # his «Попросить» while the layer is his
    "уже включено": NOOP,  # the Mini App's 409 for the same
    # planner/bot/handlers_core.py
    "↩️ Откатил: {}": CHANGE,
    "Словарь обновлён: {n} шт. Правки этого сообщения тоже подхвачу.": CHANGE,
    "Словарь обновлён: {n} шт. Поменять — пришли новый список и ответь на него /glossary.": CHANGE,
    # planner/bot/handlers_messages.py
    "Напомню {}": CHANGE,
    "{} — отложено на {}": CHANGE,
    "Записываю…": CHANGE,
    "Отменил": CHANGE,
    "Уже не актуально": NOOP,
    "⏰ Напомню {} — {}": CHANGE,  # a next-step button pressed (services/hints)
    "Уже напомню": NOOP,
    # planner/services/hints.py: the next-step button itself, nothing set before the press
    "⏰ Напомнить за день": PROPOSAL,
    "📌 Все сроки": NOOP,  # a button that only shows /dd, changes nothing
    "↩️ снято": CHANGE,  # the group feature
    # planner/services/chat_actions/share.py
    "✅ <i>теперь и у группы</i>": CHANGE,
    "<i>уже закрыто или не в itmo</i>": NOOP,
    "<i>уже у группы</i>": NOOP,
    "Твои дела из itmo и так уходят группе.": NOOP,
    "«{}» и так у группы.": NOOP,
    "<s>⏰ {}</s> — отменено": CHANGE,
    "Такое пока не разбираю: напиши текстом, запишу. Фото, PDF и xlsx — разбираю.": REFUSAL,
    # planner/features/board/__init__.py
    "🗂 Обновил сообщения плана в summary и itmo": CHANGE,
    "🗂 Обновил сообщение плана": CHANGE,  # a guest's one (his private chat or his group)
    # the group feature
    "✅ {} {} — всё-таки будет": CHANGE,
    # the group feature: the reply in the chat to «@бот запиши»
    "Записал в учёбу группы.": CHANGE,
    "☑️ Уже есть: «{}»": NOOP,
    "↩️ Убрал: {}": CHANGE,
    # the homework feature
    "Убрал и больше не предложу": CHANGE,
    '📚 <b>Новое</b> · {} — {}\n<a href="{}">открыть</a>': PROPOSAL,
    # the coach feature
    "Готово: план пришлёт {owner}. Отметка тренировки — одно сообщение: «присед 3×5 80» или «сд…": CHANGE,
    "План тренировок обновлён: /coach — посмотреть целиком.": CHANGE,
    "Записал: {text}\n{week}": CHANGE,
    "Убрал отметку.": CHANGE,
    "Убрал этот план: прежний остался.": CHANGE,
    "Этот план уже записан, ничего не менял.": NOOP,
    "Этого плана уже нет в архиве, ничего не менял.": NOOP,
    "План записан: ": CHANGE,
    # planner/features/links/gym.py
    "Сегодня уже отмечено": NOOP,
    # planner/features/links/work.py
    "hh.ru не ответил, сохранил ссылку": CHANGE,
    # the markets feature
    "Записал. ": CHANGE,
    "Убрал.": CHANGE,
    # the markets feature
    "Убрал {}.": CHANGE,
    "{} уже в списке.": NOOP,
    "Добавил {}: {}": CHANGE,
    "Убрал {}. Котировка остаётся, пока бумага в /portfolio.": CHANGE,
    # planner/features/media/vision.py
    "Закрыто": CHANGE,
    "Уже закрыт": NOOP,
    "Уже отмечено": NOOP,
    "✔️ «{}» закрыт.": CHANGE,
    "Пункт уже удалён.": NOOP,
    "«{}» уже закрыт.": NOOP,
    # the myitmo feature
    "Обновил: +{}, изменено {}, снято {}.": CHANGE,
    # the myitmo feature
    "Скрываю пары «{}»: уберу из плана и календаря при синхронизации (/myitmo sync — сейчас).": CHANGE,
    # the praise feature
    "Убрал звуки похвалы: {}.": CHANGE,
    # the praise feature
    "✅ «{t}» — закрыто. {week}": CHANGE,
    "✅ «{t}» — сделано. {week}": CHANGE,
    "✅ «{t}» сделано, едем дальше 🚀 {week}": CHANGE,
    "✅ закрыл {k}: {t}. {week}": CHANGE,
    "✅ сделано {k}: {t}. {week}": CHANGE,
    # planner/features/proactive/buttons.py
    "Оценка {} записана": CHANGE,
    "Рутина уже убрана": NOOP,
    "уже закрыто": NOOP,
    "Пункт уже закрыт": NOOP,
    "✔️ сделано ({})": CHANGE,
    "Стадия: {}": CHANGE,
    "✖️ снято": CHANGE,
    "Снято": CHANGE,
    "🔔 напомню {}": CHANGE,
    "✔️ сделано": CHANGE,
    # planner/features/proactive/routines.py
    "Убрал рутину «{}».": CHANGE,
    # the rhythm feature
    "Уже неактуально": NOOP,
    "Принято: {}": CHANGE,
    # the rhythm feature
    "Сохранены только время, топик и тип сообщения, тексты не сохраняются.": CHANGE,
    # the sport feature
    "Обновил: новых {}, сдвинуто {}, убрано {}{}.\n\n": CHANGE,
    # the sport feature
    "Скрыл: {}": CHANGE,
    # planner/services/access/__init__.py
    "уже удаляю": NOOP,
    "Готово, это твой планер. {}": CHANGE,
    "{owner} закрыл доступ. Твои данные удалятся через 30 дней, архив — ниже.": CHANGE,
    "{owner} закрыл доступ, твои данные удалены.": CHANGE,
    "Всё удалил. Захочешь вернуться — /start.": CHANGE,
    "Всё удалил.": CHANGE,
    "Ты не писал боту почти три месяца: через 7 дней удалю твои данные. Напиши что-нибудь, чтоб…": CHANGE,
    "Три месяца тишины: твои данные удалены. Захочешь вернуться — /start.": CHANGE,
    "\n\n✅ согласен": CHANGE,
    # planner/services/access/requests.py
    "✅ {} согласился и начал {}": CHANGE,
    # planner/services/access/decisions.py
    "✅ пустил {}": CHANGE,
    # planner/services/access/allowlist.py: the owner's /allow and /disallow
    "Добавил {}: после /start пущу без заявки, согласие он примет сам.": CHANGE,
    "{} уже зашёл: запись остаётся.": NOOP,
    # planner/services/access/lifetime.py
    "{}: 90 дней тишины, данные удалены": CHANGE,
    # planner/services/assistant.py
    "Не записал: напиши дело одной строкой, пришлю квитанцию. {how} — ответь на квитанцию {repl…": REFUSAL,
    "{why}: записал как есть, без даты и разбора.": CHANGE,
    "{why}: записал как есть, без даты и без напоминаний.": CHANGE,
    # planner/services/plan_check.py: the line under a reply that may be false. No NOOP: what he asked is not so
    "План этим сообщением не менял.": REFUSAL,
    # planner/services/capture.py
    "↩️ убрал": CHANGE,
    "📌 ": CHANGE,
    "Уже убрал": NOOP,
    "Убрал": CHANGE,
    "📝 в {}: «{}»": CHANGE,
    "📝 заметка: «{}»": CHANGE,
    "📌 как есть: «{}»": CHANGE,
    "☑️ уже в плане: «{}»": NOOP,
    "Уже записано": NOOP,
    "Записал": CHANGE,
    "Уже в плане": NOOP,
    # planner/services/chat_actions/memory.py: «яз это общее языкознание» → «Да»
    "✅ <i>сокращение «{}» = {} (список: /glossary)</i>": CHANGE,
    "<i>«{}» и так = {} (список: /glossary)</i>": NOOP,
    # planner/services/chat_actions/subjects_fix.py: the report is a proposal (changes only after «Да»)
    "Поменяю {}: {}": PROPOSAL,
    "Уберу «null» у {}: {}": PROPOSAL,
    "✅ <i>предметы: поменял у {}{} (вернуть: /undo)</i>": CHANGE,
    ", убрал «null» у {}": CHANGE,
    # planner/services/capture_edits.py
    "Уже убрал.": NOOP,
    "↩️ откатил": CHANGE,
    "Уже {}: ничего не менял.": NOOP,
    "Уже по предмету {}: ничего не менял.": NOOP,
    "📚 предмет: {}": CHANGE,
    "Отметил: важное.": CHANGE,
    "Отметил: не горит.": CHANGE,
    "Отметил: обычное.": CHANGE,
    # planner/services/cards.py
    "✅ в календаре": CHANGE,
    "✅ принято": CHANGE,
    "✅ принято, календарь недоступен — повторю позже": CHANGE,
    "✅ принято, в календарь не записалось": CHANGE,
    # planner/services/chat_actions/__init__.py
    "✅ <i>{} = {}</i>": CHANGE,
    "✅ <i>{}</i>": CHANGE,
    "ссылка для «{}»: {} {} вместо ссылки из my.itmo": PROPOSAL,
    "<i>ок, ничего не меняю</i>": NOOP,
    "<i>и так {} = {}</i>": NOOP,
    "<i>уже решено</i>": NOOP,
    # planner/webapp/upload.py (the «Учёба» screen's file: a second «Добавить», a second file while one is read)
    "уже решено": NOOP,
    "Уже читаю файл": REFUSAL,
    # planner/services/chat_actions/done.py (and a mark in the rhythm feature)
    "<i>уже закрыто</i>": NOOP,
    "✅ <i>закрыл</i>": CHANGE,
    "закрыл {}": CHANGE,
    "стадия сдвинута: {}": CHANGE,
    "уже закрыты: {}": NOOP,
    "✅ <i>закрыл все</i>": CHANGE,
    "✅": CHANGE,
    "✅ <i>стадия: {}</i>": CHANGE,
    # planner/services/chat_actions/drop.py
    "🗑 <i>убрал из плана</i>": CHANGE,
    "✅ <i>переименовал: «{}»</i>": CHANGE,
    "<i>и так: ничего не менял</i>": NOOP,
    "<i>и так: {}</i>": NOOP,  # the level he asks for is the level it has
    "✅ <i>перенёс «{}» на {}, второй пункт убрал</i>": CHANGE,
    "✅ <i>«{}» и так на {}; второй пункт убрал</i>": CHANGE,
    # planner/services/chat_actions/memory.py
    "✅ <i>скрываю пары «{}» (список: /myitmo hide)</i>": CHANGE,
    "✅ <i>ссылка для «{}»: {} — в /day, утре и перед парой (список: /memory)</i>": CHANGE,
    "✅ <i>запомнил (список: /memory)</i>": CHANGE,
    "<i>пары «{}» и так не показываю (список: /myitmo hide)</i>": NOOP,
    "<i>у «{}» и так эта ссылка (список: /memory)</i>": NOOP,
    "✅ <i>пар в расписании +{} (/classes)</i>": CHANGE,
    "<i>эти пары и так в расписании (/classes)</i>": NOOP,
    "<i>это и так помню (список: /memory)</i>": NOOP,
    "Такие пары уже скрываю: «{}» (список: /myitmo hide).": NOOP,
    # planner/services/chat_actions/move.py
    "✅ <i>перенёс: {}</i>": CHANGE,
    "<i>и так {}: ничего не менял</i>": NOOP,
    "Уже так: {}{}": NOOP,
    # planner/services/chat_actions/skip.py
    "✅ <i>перенёс: {} → {}</i>": CHANGE,
    "<i>уже снято</i>": NOOP,
    "✅ <i>отменил: {}</i>": CHANGE,
    "{} «{}» и так нет.": NOOP,
    "Уже так: {}": NOOP,
    "{} «{}» и так есть.": NOOP,
    # planner/services/intake.py
    "Словарь сокращений обновлён: {} шт.": CHANGE,
    # planner/services/replies.py
    "🕒 время обновлено": CHANGE,
    # planner/services/reminders.py
    "Время не разобрал — {why}; записал как есть": CHANGE,
    # planner/text/guest_settings.py
    "и так {}": NOOP,
}

# Literals the lexicon flags that are no claim: a prompt to the model, a word list, a hint or a header.
IGNORED: set[str] = {
    # planner/services/trace_why.py: /why retells a past message from its trace and the journal rows of it: no claim
    # of a deed of this reply, which changes nothing
    "План не менял.",
    "закрыл",
    "убрал из плана",
    "убрал давний день, которого в строке нет: {}",
    "убрал время {}: это минута, когда ты писал",
    "убрал сегодняшний день: ты его не называл",
    "«на этой неделе» — не день, убрал {}",
    "модель написала «{}», а ничего не сделано: эту фразу убрал",
    "заметку сохранил твоими словами целиком",
    "модель пропустила строку: записал её как есть",
    "Изменил: {}.",
    "Поменял настройку {}.",
    "Изменил {}",
    "Отменил прошлое изменение: {}",
    "Записал: {}",
    "Код поправил: {}.",
    "модель ответила «{}», а план остался как был: ответ не убрал, а дописал под ним, что план …",
    # planner/text/tone.py: the evening's ask to mark what is done in each tone, no claim of the bot's own
    "Задачи на сегодня — отметь, что сделано:",
    "Ну что, что из этого реально сделал? Отметь честно:",
    # planner/text/tone.py: a style paragraph of the model's prompt, no claim of the bot's own
    "Тон: дерзкий. Пиши на «ты», прямо и с подколкой: можно поддеть за висящие и перенесённые д…",
    # the forum feature: what he should do to give the bot its rights, no claim of the bot's own
    "Я в группе не админ. Нажми «Сделать меня админом» и выбери эту группу — права уже отмечены…",
    # the phrase feature: what the drafts' buttons will do, and the mark of a taken line
    "<i>«Взять» — добавлю в твои фразы, «Не то» — больше не предложу.</i>",
    "✅ ",
    # planner/text/guest_settings.py: what a key of his /settings is
    "итог месяца 1-го числа: картинка закрытого за месяц",
    # the phrase feature: a phrase of the built-in set, a statement to himself, not a report of the bot
    "Сданные лабы и закрытые дела остаются сделанными, даже когда я о них не думаю.",
    # the mycal feature: the clause the Mini App cuts from CONNECTED (no chat message there), not a text sent
    " Ссылку из чата удалил.",
    # the forum feature: the offer before anything is done
    "Разложу планер по темам в твоей группе: план, разговор со мной, сводки и учёба — отдельно.…",
    # the mycal feature: his /help line, how to connect his calendar
    "кинь: закрытую ссылку iCal своего календаря (Google: настройки → «Интеграция календаря»; Я…",
    # planner/features/media/__init__.py: another person's /help line
    "Фото, PDF и xlsx — кидай сюда, запишу в план",
    # planner/services/access/decisions.py: the welcome after «Согласен», how to use the bot
    "Готово, это твой планер. Пиши сюда как в «Избранное»: «сдать отчёт до пятницы», «напомни в…",
    # planner/services/access/__init__.py: the terms' «Подробнее» and its «Новое в условиях» line: what the
    # owner sees counted («сколько утренних планов бот прислал»), no claim of a change
    "Это планер: кидаешь дела, фото и дедлайны своими словами — бот раскладывает и напоминает.\n…",
    "Новое в условиях: {owner} видит ещё несколько чисел — в скольких днях ты открывал приложен…",
    # planner/services/access/__init__.py: a guest's /start, how to use the bot
    "Пиши сюда как в «Избранное», своими словами — я разложу в план и верну вовремя.\n\nНапример:…",
    # planner/services/access/__init__.py: the bot's profile before /start, what it is for
    "Кидай сюда дела как в „Избранное“ — разложу по дням и напомню вовремя.\nВход по заявке.",
    # planner/services/tickets.py: the card's header line for the bot's message he complains about
    "↩️ на сообщение бота: ",
    # planner/bot/handlers_core.py
    "Пиши как в «Избранное»: дела, сроки, фото расписания. Покажу, что записал; не то — жми «Не…",  # the short /help
    "/memory — что бот запомнил по твоим просьбам в «бот» («запомни: …»); /memory -2 — забыть п…",
    "/memory — что я запомнил; /export — архив; /forget — удалить всё; /bug — пожаловаться влад…",
    "топик закрыт: сделай бота админом группы",
    # planner/features/board/__init__.py
    "/board — обновить сообщения плана (удалённое пришлю заново)",
    # the group feature: the chat's /help
    "«@бот запиши» ответом на сообщение с дедлайном — запишу его в учёбу группы",
    # the group feature: the sign-up answers (a link, an answer, a line to the owner)
    '📝 Запись на {}: <a href="{}">открыть таблицу</a>',
    "📝 Таблицы записи по {} у меня нет",
    "📝 В беседе спросили про запись на {}, а таблицы с этим предметом нет. Есть своя — /watch s…",
    # planner/features/study/pairs.py
    "📚 Открытых дел по учёбе нет",
    "📚 <b>Открытое по учёбе</b>{} · {}",
    "📚 <b>Твоё по неделям</b> · {}",
    "📚 {}: открытых дел по учёбе нет",
    # the group feature
    "📌 {} · {}",
    "📌 {}",
    # the homework feature
    "документ закрыт: Google просит вход",
    # the homework feature
    "📚 <b>Задания из источников</b> (раз в 6 часов)",
    '📝 {}: документ с заданиями правили, новых работ не нашёл — <a href="{}">открыть</a>',
    "• {}: {} {}, обновлено {}",
    # the homework feature
    "📚 {}: {}.",
    # planner/features/links/gym.py
    "Тренировка выполнена",
    # the markets feature
    "отменён",
    # planner/features/media/vision.py
    "Ты разбираешь файл (фото, скриншот или PDF), который пользователь прислал в свой личный пл…",
    "стадия: {}",
    # the myitmo feature
    "my.itmo: {} пар на {} дней, обновлено {}. Пары — в календаре «{}», ссылка на онлайн-пару —…",
    "Скрываю:\n",
    # planner/features/proactive/evening.py
    " <i>(перенесено без ответа)</i>",
    "\n\nРутины на сегодня — отметь, что сделано:",
    # planner/features/proactive/monthly.py
    "Закрыто <b>{}</b> {}",
    "закрыл больше, чем в {}: {} против {}",
    "лучшая неделя — {}–{}: {} закрыто",
    ". Лучший день — <b>{}.{}</b>: {} закрыто",
    "закрыто пунктов",
    # planner/features/proactive/prompts.py
    "Сделано",
    # planner/features/proactive/vault_out.py
    "Сделано: {} · перенесено: {} · снято: {}",
    "Перенесено",
    "Закрыто: {}",
    " · снято: {}",
    "Лучший день: {}.{} ({} закрыто)",
    # planner/features/proactive/weekly.py
    "Сделано: {}",
    "Перенесено: {}",
    "Снято: {}",
    "Рутин выполнено: {} из {}",
    # the rhythm feature
    "Ты помогаешь человеку понять его реальный распорядок. На входе JSON с агрегатами за нескол…",
    "Лабы и дз чаще всего закрываются в {} ({} из {}), а в плане для них {}.",
    "План на {} чаще не выполняется: из {} пунктов перенесено {}, снято {}.",
    # the rhythm feature
    "На входе JSON с агрегатами одной недели планера: plan (closed — закрыто, rolled — перенесе…",
    "дней, где план закрыт больше чем наполовину, не было",
    "{} — закрыто {} из {}",
    "{} — перенесено {}, снято {} из {}",
    # planner/features/schedule/itmo.py
    "🎓 По вузу всё закрыто.",
    # the signup feature
    "📝 <b>Слежу за таблицами записи</b> (только читаю, пинг в личку)",
    "📝 Таблиц записи для беседы нет",
    "📝 <b>Свободно в таблицах записи</b>",
    # the signup feature
    "📝 <b>{}</b>: можно записаться",
    "📝 <b>{}</b>: новая вкладка записи",
    # planner/scheduler.py
    "✅ задача {} снова работает{}",
    # planner/services/assistant.py
    "Ты — ассистент внутри личного Telegram-бота-планера владельца. Бот сам ведёт его план: чит…",
    "- план ты сам не меняешь и никогда не пишешь, что сделал («добавил в план», «записал», «пе…",
    "Уже скрытые пары my.itmo (их нет в плане, не предлагай скрыть другие вместо них): ",
    # planner/services/assistant.py: the reply guard's word table, regex fragments
    "готово сделано выполнено записано добавлено сохранено удалено перенесено обновлено",
    "перенес[её]н перемещ[её]н обновл[её]н удал[её]н сохран[её]н убран исправл[её]н изменен изм…",
    "внес внёс перенес перенёс внесл[аи] перенесл[аи] напомню добавлю добавляю допишу дописываю…",
    # planner/services/capture.py
    "Запись в план (поля capture, capture_topic, capture_lines): бот сам ведёт его план, новост…",
    "📌 В план",
    # planner/services/cards.py
    "📝",
    "↩️",
    "↩️ Вернуть",
    # planner/services/chat_actions/__init__.py
    'Действия (поля action и action_arg; в остальных случаях action = "none", action_arg = ""):…',
    "- move — он просит перенести дело из плана на другой день, в другую тему или убрать у него…",
    "- move — он просит перенести дело из плана на другой день или убрать у него дату или дедла…",
    "✅ Да",
    # planner/services/history.py
    "сделано",
    # planner/services/reminders.py
    "Ты разбираешь просьбу поставить напоминание в Telegram-боте. Верни JSON:\n- is_reminder: tr…",
    # planner/features/study/deeds.py
    "📝 <b>Без даты</b>\n",
    # planner/text/asked.py (the small-talk word list)
    "принял",
    "принято",
    # planner/text/study_query.py
    "уже",
}


# --- the oracle: the base before and after -------------------------------------------------------------------

ITEM_COLUMNS = ("type", "title", "topic", "subject", "stage", "status", "start_at", "end_at", "all_day")
_VOLATILE = {"updated_at", "created_at"}


@dataclass(frozen=True)
class Snapshot:
    items: dict[int, dict[str, Any]]
    journal: dict[int, dict[str, Any]]
    captures: dict[int, tuple[Any, ...]]
    reminders: dict[int, tuple[Any, ...]]
    settings: dict[str, str]


async def snapshot(ctx: Any) -> Snapshot:
    """What a claim can be about: items, the journal, captures, reminders and his settings (not the bot's own
    «state:» bookkeeping, the chat's history, usage or the pending «Да» rows)."""
    db = ctx.db
    items = {r["id"]: {c: r[c] for c in ITEM_COLUMNS}
             for r in await db.fetchall(f"SELECT id, {', '.join(ITEM_COLUMNS)} FROM items")}
    journal = {r["id"]: {"action": r["action"], "item_id": r["item_id"], "before": r["before"], "after": r["after"],
                         "undone": r["undone"]}
               for r in await db.fetchall("SELECT id, action, item_id, before, after, undone FROM journal")}
    captures = {r["id"]: (r["state"], r["topic"], r["item_ids"], r["kept_ids"])
                for r in await db.fetchall("SELECT id, state, topic, item_ids, kept_ids FROM captures")}
    reminders = {r["id"]: (r["text"], r["due_at"], r["sent"])
                 for r in await db.fetchall("SELECT id, text, due_at, sent FROM reminders")}
    settings = {r["key"]: r["value"] for r in await db.fetchall("SELECT key, value FROM settings "
                                                                 "WHERE key NOT LIKE 'state:%'")}
    return Snapshot(items, journal, captures, reminders, settings)


def _changed(before: dict[Any, Any], after: dict[Any, Any]) -> dict[Any, tuple[Any, Any]]:
    return {k: (before.get(k), after.get(k)) for k in before.keys() | after.keys() if before.get(k) != after.get(k)}


def _same_snapshot(row: dict[str, Any]) -> bool:
    def load(raw: Any) -> Any:
        if raw is None:
            return None
        data = json.loads(raw)
        return {k: v for k, v in data.items() if k not in _VOLATILE} if isinstance(data, dict) else data

    return load(row["before"]) == load(row["after"])


@dataclass
class Diff:
    items: dict[int, tuple[Any, Any]] = field(default_factory=dict)
    journal: list[dict[str, Any]] = field(default_factory=list)  # the new rows, each with its id
    captures: dict[int, tuple[Any, Any]] = field(default_factory=dict)
    reminders: dict[int, tuple[Any, Any]] = field(default_factory=dict)
    settings: dict[str, tuple[Any, Any]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.items or self.journal or self.captures or self.reminders or self.settings)

    def __str__(self) -> str:
        if not self:
            return "unchanged"
        parts = [f"journal +{len(self.journal)} {[r['action'] for r in self.journal]}" if self.journal else "",
                 f"items {sorted(self.items)}" if self.items else "",
                 f"captures {sorted(self.captures)}" if self.captures else "",
                 f"reminders {sorted(self.reminders)}" if self.reminders else "",
                 f"settings {sorted(self.settings)}" if self.settings else ""]
        return "; ".join(p for p in parts if p)


def diff(before: Snapshot, after: Snapshot) -> Diff:
    new_rows = [{"id": i, **after.journal[i]} for i in sorted(after.journal.keys() - before.journal.keys())]
    return Diff(_changed(before.items, after.items), new_rows, _changed(before.captures, after.captures),
                _changed(before.reminders, after.reminders), _changed(before.settings, after.settings))


async def receipt_items(ctx: Any, bot_msg_ids: list[int]) -> list[int]:
    """The items of the receipts (bot messages) he replied to or pressed under: what a «Уже в itmo» is about."""
    found: list[int] = []
    for msg_id in bot_msg_ids:
        for r in await ctx.db.fetchall("SELECT item_ids, kept_ids FROM captures WHERE bot_msg_id = ?", (msg_id,)):
            found += [int(i) for i in [*json.loads(r["item_ids"] or "[]"), *json.loads(r["kept_ids"] or "[]")]]
    return found


# --- a reader of his words: what he asked to be so ----------------------------------------------------------

_MONTHS = ("янв", "фев", "мар", "апр", "ма", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
_WEEKDAYS = (("пн", "понедельник"), ("вт", "вторник"), ("ср", "сред"), ("чт", "четверг"), ("пт", "пятниц"),
             ("сб", "суббот"), ("вс", "воскресень"))
_TOPICS = {"summary": "summary", "саммари": "summary", "itmo": "itmo", "итмо": "itmo", "учеб": "itmo",
           "учёб": "itmo", "it": "it", "work": "work", "работ": "work", "me": "me", "gym": "gym", "зал": "gym",
           "fam": "fam", "семья": "fam", "семью": "fam", "семье": "fam", "семейн": "fam"}
_DOT_DATE_RE = re.compile(r"(?<![\d:.,])(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?(?![\d:])")
_MONTH_DATE_RE = re.compile(r"(?<![\d:.,])(\d{1,2})\s+(" + "|".join(_MONTHS) + r")[а-я]*")
_NTH_RE = re.compile(r"(?<![\d:.,])(\d{1,2})(?:\s*-?\s*(?:е|го|ое|ого)\b|\s+числ\w*)")
_ON_N_RE = re.compile(r"\bна\s+(\d{1,2})\b(?![\d:.,])(?!\s*(?:час|мин|дн|ден|недел|раз|%))")
_TIME_RE = re.compile(r"(?<![\d.])(\d{1,2}):(\d{2})(?!\d)")
_UNDATED_RE = re.compile(r"\bбез\s+(?:даты|дедлайна|срока|дня)\b")
_TOPIC_RE = re.compile(r"(?:^|\b(?:в|во|на|это)\s+|·\s*)(" + "|".join(_TOPICS) + r")[а-яa-z]*\b")


@dataclass(frozen=True)
class Ask:
    """What a text names: each day form (the item must be on one of its dates), a time, a topic, «без даты»."""

    days: tuple[frozenset[date], ...] = ()
    time: str | None = None
    topic: str | None = None
    undated: bool = False

    def __bool__(self) -> bool:
        return bool(self.days or self.time or self.topic or self.undated)


def _nth(n: int, today: date) -> frozenset[date]:
    """«27е», «на 27»: the nearest 27th from today on."""
    for k in range(13):
        year, month = divmod(today.month - 1 + k, 12)
        try:
            day = date(today.year + year, month + 1, n)
        except ValueError:
            continue
        if day >= today:
            return frozenset({day})
    return frozenset()


def _dated(d: int, m: int, today: date) -> frozenset[date]:
    """«20.10», «27 окт»: that day this year or the next (an overdue item keeps its day)."""
    found = set()
    for year in (today.year, today.year + 1):
        try:
            found.add(date(year, m, d))
        except ValueError:
            pass
    return frozenset(found)


def read_ask(text: str, today: date) -> Ask:
    low = " ".join(text.lower().replace("ё", "е").split())
    days: list[frozenset[date]] = []
    taken: list[tuple[int, int]] = []

    def free(m: re.Match[str]) -> bool:
        return not any(s < m.end() and m.start() < e for s, e in taken)

    for m in _DOT_DATE_RE.finditer(low):
        days.append(_dated(int(m[1]), int(m[2]), today))
        taken.append(m.span())
    for m in _MONTH_DATE_RE.finditer(low):
        if free(m):
            days.append(_dated(int(m[1]), next(i for i, s in enumerate(_MONTHS, 1) if m[2].startswith(s)), today))
            taken.append(m.span())
    for rx in (_NTH_RE, _ON_N_RE):
        for m in rx.finditer(low):
            if free(m):
                days.append(_nth(int(m[1]), today))
                taken.append(m.span())
    for word in re.findall(r"[а-я]+", low):
        named = {"сегодня": 0, "завтра": 1, "послезавтра": 2}.get(word)
        if named is not None:
            days.append(frozenset({today + timedelta(days=named)}))
            continue
        for wd, (short, stem) in enumerate(_WEEKDAYS):
            if word == short or word.startswith(stem):  # «пт», «вт, 27 окт»: a day of that weekday, any week
                days.append(frozenset(today + timedelta(days=k) for k in range(-7, 60)
                                      if (today + timedelta(days=k)).weekday() == wd))
    times = [f"{int(h):02d}:{mm}" for h, mm in _TIME_RE.findall(low) if int(h) < 24]
    topic = next((_TOPICS[m[1]] for m in _TOPIC_RE.finditer(low)), None)
    return Ask(tuple(d for d in days if d), times[0] if times else None, topic, bool(_UNDATED_RE.search(low)))


def _local(raw: str | None, tz: Any) -> datetime | None:
    return datetime.fromisoformat(raw).astimezone(tz) if raw else None


def unmet(ask: Ask, item: dict[str, Any], tz: Any) -> list[str]:
    """What of the ask the item is not."""
    start = _local(item["start_at"], tz)
    wrong = []
    for days in ask.days:
        if start is None or start.date() not in days:
            wrong.append(f"on {start.date() if start else 'no day'}, not {' / '.join(map(str, sorted(days)))}")
    if ask.time and (start is None or item["all_day"] or f"{start:%H:%M}" != ask.time):
        wrong.append(f"at {f'{start:%H:%M}' if start and not item['all_day'] else 'no time'}, not {ask.time}")
    if ask.topic and item["topic"] != ask.topic:
        wrong.append(f"in {item['topic']}, not {ask.topic}")
    if ask.undated and start is not None:
        wrong.append(f"still on {start.date()}, not «без даты»")
    return wrong


# --- the rules -----------------------------------------------------------------------------------------------


def _norm(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def named_items(text: str, snap: Snapshot) -> set[int]:
    """The items whose titles the text shows (a receipt clips a title at 60 characters)."""
    low = _norm(text)
    return {i for i, item in snap.items.items() if len(t := _norm(item["title"])) >= 3 and t[:40] in low}


def _without_titles(text: str, snap: Snapshot, ids: set[int]) -> str:
    low = _norm(text)
    for i in ids:
        low = low.replace(_norm(snap.items[i]["title"])[:40], " ")
    return _QUOTED_RE.sub(" ", low)


def _unbacked(line: str, text: str, before: Snapshot, after: Snapshot, d: Diff) -> list[str]:
    """R1 for one change claim: what the base lacks for it to be true (empty: it is)."""
    rows = [r for r in d.journal if not _same_snapshot(r)]  # a row whose before is its after changed nothing
    named = named_items(text, after) | named_items(text, before)
    said = verbs(line) or [None]
    missing = []
    for actions in said:
        if actions == "settings" and not d.settings:
            missing.append("no setting changed")
        elif actions == "reminders" and not d.reminders:
            missing.append("no reminder changed")
        elif isinstance(actions, frozenset) and not any(r["action"] in actions for r in rows):
            missing.append(f"no journal row of {'/'.join(sorted(actions))}")
        elif actions is None and not rows and (named or not (d.settings or d.reminders)) and not missing:
            missing.append("no journal row")
    about_items = any(isinstance(a, frozenset) or a is None for a in said)
    if not missing and about_items and named and rows and not any(r["item_id"] in named for r in rows):
        titles = ", ".join((after.items.get(i) or before.items[i])["title"] for i in sorted(named))
        missing.append(f"no row on the item it names ({titles})")
    return missing


def check(before: Snapshot, after: Snapshot, shown: list[Shown], *, asked: list[str], about: set[int],
          today: date, tz: Any) -> list[str]:
    """The contract over one step: the problems found (empty: the step keeps it)."""
    d = diff(before, after)
    problems: list[str] = []
    claimed: list[tuple[str, str, Shown]] = []  # (class, line, where)
    for s in shown:
        if s.kind == "react":
            continue
        if s.same:
            claimed.append((CHANGE, f"✎ «{s.text.splitlines()[0] if s.text else ''}» drawn again, the same", s))
            continue
        claimed += [(cls, line, s) for line in s.new if (cls := classify(line)) is not None]
    changes = [(line, s) for cls, line, s in claimed if cls == CHANGE]
    for line, s in changes:  # R1
        if missing := _unbacked(line, s.text, before, after, d):
            problems.append(f"R1: «{line}» claims a change, but {'; '.join(missing)} (the base: {d})")
    if not changes:
        quiet = next(((cls, line) for cls, line, _ in claimed if cls in (NOOP, PROPOSAL, REFUSAL)), None)
        if quiet is not None and d:  # R2, R3: nothing changes on a no-op, a proposal or a refusal
            rule = "R3" if quiet[0] == PROPOSAL else "R2"
            problems.append(f"{rule}: «{quiet[1]}» says nothing is changed yet, but the base has {d}")
        for cls, line, s in claimed:  # R2: what he named, and what the no-op itself says, is so
            if cls == NOOP:
                problems += _unmet_noop(line, s, after, asked=asked, about=about, today=today, tz=tz)
    if d and not shown:  # R5
        problems.append(f"R5: the base changed ({d}) and the owner was told nothing")
    return problems


def _unmet_noop(line: str, s: Shown, after: Snapshot, *, asked: list[str], about: set[int], today: date,
                tz: Any) -> list[str]:
    ids = named_items(s.text, after) or set(about)
    problems = []
    for item_id in sorted(i for i in ids if i in after.items):
        item = after.items[item_id]
        if item["status"] in ("done", "dropped"):  # nothing he named can hold: it must say the item is gone
            if not CLOSED_RE.search(line):
                problems.append(f"R2: «{line}», but «{item['title']}» is {item['status']}")
            continue
        sources = [("he asked", read_ask(_without_titles(t, after, ids), today)) for t in asked]
        sources.append(("it says", read_ask(_without_titles(line, after, ids), today)))
        for who, ask in sources:
            if ask and (wrong := unmet(ask, item, tz)):
                problems.append(f"R2: «{line}», but {who} so and «{item['title']}» is {', '.join(wrong)}")
    return problems
