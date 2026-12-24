"""Pure heuristics over a plan line: words, days, times, remarks, links (no model, no I/O)."""

from __future__ import annotations

import re
from datetime import time

from planner.text.dates import (
    MONTH_OF,
    MONTH_SHORT,
    WEEKDAY_SHORT,
    has_explicit_date,
    normalize_times,
)

_WORD_RE = re.compile(r"\w+")
_TRAINING_WORDS = {"тренировка", "тренировки", "трен", "трень", "зал", "качалка", "gym"}


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower().replace("ё", "е"))


def user_words_title(title: str, segment_text: str, *, first: bool = True) -> str:
    """Keep the model's title only if it uses the user's own words (it may drop dates, never rephrase).
    first: the line's first item, which starts where the line does (a later one is the rest of a split line)."""
    words = _words(title)
    source = _words(segment_text)
    if not words or any(w not in source for w in words):
        return segment_text
    # Before the title only a date, the request or a label with «:» may go — never the deed's name («дача (…)»)
    head = source[:source.index(words[0])]
    dropped = segment_text[:_word_at(segment_text, len(head))]
    if first and any(not _droppable(w) for w in head) and ":" not in dropped:
        return segment_text
    return title.strip()


def _word_at(text: str, n: int) -> int:
    """Where the n-th word of the text starts (its length past the last word)."""
    starts = [m.start() for m in _WORD_RE.finditer(text)]
    return starts[n] if n < len(starts) else len(text)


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


# Today as he writes it in a hurry: the model dates these right, the code must keep it
_TODAY_SLANG_RE = re.compile(r"(?<![а-яё])(?:с[её]дня|щас|до\s+конца\s+дня)(?![а-яё])", re.IGNORECASE)


# «в прошлую пятницу», «вчера», «сдал в пятницу»: a day gone by
_GONE_RE = re.compile(r"\b(?:прошл\w+|вчера|позавчера|назад|\w{2,}(?:л|ла|ло|ли|лся|лась|лись))\b")


def of_the_past(text: str) -> bool:
    return bool(_GONE_RE.search(text.lower().replace("ё", "е")))


def names_day(text: str) -> bool:
    """A date or a day word in the text itself (a time or «собес» alone names no day); «сёдня», «щас» name today."""
    return has_explicit_date(text) or bool(_DAY_WORD_RE.search(text)) or bool(_TODAY_SLANG_RE.search(text))


# An infinitive opens a deed («позвонить», «сдать», «нести», «лечь»); these words only look like one
_INFINITIVE_RE = re.compile(r"[а-я]{2,}(?:ть|ти|чь)(?:ся|сь)?")
_NOT_INFINITIVE = {"быть", "есть", "опять", "чуть", "путь", "мать", "пять", "сеть", "дети", "кости", "гости",
                   "части", "почти", "лишь"}
_LEAD_WHEN = {"седня", "щас", "конца", "дня", "утром", "днем", "вечером", "ночью"}


def has_infinitive(text: str) -> bool:
    return any(w not in _NOT_INFINITIVE and _INFINITIVE_RE.fullmatch(w) for w in text.lower().replace("ё", "е").split())


_HOUR_WORDS = {"час": 1, "часу": 1, "два": 2, "двум": 2, "двух": 2, "три": 3, "трем": 3, "трех": 3, "четыре": 4,
               "четырем": 4, "четырех": 4, "пять": 5, "пяти": 5, "шесть": 6, "шести": 6, "семь": 7, "семи": 7,
               "восемь": 8, "восьми": 8, "девять": 9, "девяти": 9, "десять": 10, "десяти": 10, "одиннадцать": 11,
               "одиннадцати": 11, "двенадцать": 12, "двенадцати": 12}

# A thing he comes to at its hour. A word right after a preposition is what a deed is about («отчёт о встрече»,
# «билеты на концерт»); a doctor is met after one («к врачу»)
_MEETING_RE = re.compile(
    r"встреч[аиу]|созвон\w{0,2}|звон(?:ок|ки)|собес\w*|интервью|собрани[ея]|совещани[ея]|планерк[аиу]|митап|прием|визит|"
    r"консультаци[яиюй]|пар[аыу]|лекци[яию]|семинары?|практик[аиу]|кр|контрольн\w+|экзамены?|зачеты?|коллок\w*|"
    r"коллоквиумы?|клк|защит[аыу]|уроки?|заняти[ея]|тренировк[аиу]|трен|зал|йог[аиу]|бассейн|матч|игр[аыу]|турнир|"
    r"репетици[яию]|концерты?|спектакл[ьи]|кино|выставк[аиу]|экскурси[яию]|примерк[аиу]|маникюр|стрижк[аиу]|"
    r"вечеринк[аиу]|праздник|свадьб[аыу]|обед|ужин|завтрак|поезд|рейс|самолет|автобус|вылет")
_DOCTOR_RE = re.compile(r"\bк(?:о)?\s+(?:\w+\s+)?(?:врач|доктор|стоматолог|зубн|окулист|терапевт|хирург|психолог|"
                        r"парикмахер|мастер|репетитор|нотариус|юрист)\w*")
_PREPOSITIONS = {"в", "во", "к", "ко", "о", "об", "обо", "на", "для", "по", "с", "со", "из", "от", "до", "за", "про",
                 "перед", "после", "без", "у", "под", "при"}
# «к 18:00», «до 18», «к шести»: a term, not the hour a thing begins
_TERM_RE = re.compile(r"\b(?:к|до)\s+(?:\d{1,2}(?:[:.]\d{2})?(?![\d.])|полуночи\b|полудню\b|"
                      rf"(?:{'|'.join(_HOUR_WORDS)})\b)")
_SPAN_RE = re.compile(rf"\bс\s+(?:\d{{1,2}}(?:[:.]\d{{2}})?|{'|'.join(_HOUR_WORDS)})\s+до\b")


def is_meeting(title: str) -> bool:
    """«созвон с редактором», «к врачу»; not «отчёт о встрече», not «дз по физике», not «хлеб»."""
    words = _words(title)
    return bool(_DOCTOR_RE.search(" ".join(words))) or any(
        _MEETING_RE.fullmatch(w) and (n == 0 or words[n - 1] not in _PREPOSITIONS) for n, w in enumerate(words))


def by_an_hour(line: str) -> bool:
    """«к 18:00», «до шести»; not the end of a span («с 10 до 18»)."""
    low = line.lower().replace("ё", "е")
    return bool(_TERM_RE.search(low)) and not _SPAN_RE.search(low)


# A line of a list that is no deed of its own when nothing says what to do or when
_HEADING_RE = re.compile(r"(?:спис(?:ок|ки)|покупки|дела|задачи|продукты|темы|заметки|разное|итого|важное|срочное|"
                         r"планы?\s+(?:на|дня|недели))\b")
# for whom or for when the lines under it are; «к врачу», «на стрижку» are deeds
_FOR_THE_LINES_RE = re.compile(r"для(?: [а-я]+){1,2}|на (?:эти |следующие )?(?:выходные|каникулы|праздники|"
                               r"неделю|месяц)|к (?:празднику|праздникам|выходным|отпуску|поездке|новому году|"
                               r"дню рождения)")
_SERVICE_WORDS = {"запиши", "запишите", "добавь", "добавьте", "внеси", "вот", "это", "еще", "также", "спасибо",
                  "привет", "пожалуйста", "план", "список", "в", "мне", "мой", "и"}


def names_no_deed(line: str, *, over_lines: bool = False) -> bool:
    """A heading («список на праздник», «Покупки:», «Дела на завтра»), a word alone («физика»: the parse takes a bare
    subject for a heading), a day alone or words said to the bot. A verb or a day beside them makes a deed of it.
    over_lines: other lines stand under this one, so «для мамы» is their heading."""
    words = _words(line)
    if not words or line.rstrip().endswith(":") or bare_when(line) or all(w in _SERVICE_WORDS for w in words):
        return True
    said = " ".join(words)
    heading = _HEADING_RE.match(said)
    if heading and bare_when(said[heading.end():]):
        return True
    if has_infinitive(line) or mentions_when(line):
        return False
    if over_lines and _FOR_THE_LINES_RE.fullmatch(said):
        return True
    return len(words) == 1 or heading is not None


def deed_for_a_day(text: str) -> bool:
    """«щас полить цветы», «завтра в 9 купить молоко»: a day named and, past the words of when, an infinitive
    first — a plain deed, never a question. The model's «maybe» on these is a hedge."""
    if "?" in text or not names_day(text):
        return False
    for word in _words(text):
        if word.isdigit() or word in _WHEN_ONLY or word in _LEAD_WHEN or _DAY_WORD_RE.fullmatch(word):
            continue
        return word not in _NOT_INFINITIVE and bool(_INFINITIVE_RE.fullmatch(word))
    return False


def mentions_when(text: str) -> bool:
    """A date, a time or a day word: worth a model call even in a notes topic."""
    return has_explicit_date(text) or bool(_WHEN_RE.search(text))


def is_plain_note(src_text: str, lines: str) -> bool:
    """Only a real note keeps his whole message: the model's lines carry no date and he asked for no task. A dated
    deed written in a note topic takes the model's lines (a range, a deadline)."""
    return not (mentions_when(lines) or _ASK_TASK_RE.search(src_text))


# Words that only say when: a line of nothing else («19:00», «в 18:30», «12 ноября») is no deed.
_WHEN_ONLY = {"в", "во", "к", "с", "до", "на", "от", "и", *MONTH_OF, *MONTH_SHORT, *WEEKDAY_SHORT}
# «вечером позвонить», «к вечеру», «с утра» name today as much as «сегодня» does.
_PART_OF_DAY_RE = re.compile(
    r"(?<![а-яё])(?:утром|днем|днём|вечером|ночью|(?:к|до|с|после)\s+(?:вечер[уа]|утра|обед[уа]|ночи))(?![а-яё])", re.I)
_PART_OF_DAY_WORDS = {"утром", "днем", "вечером", "ночью", "вечеру", "вечера", "утра", "обеду", "обеда", "ночи"}
# «на этой неделе» names no day: the date the model gave (today, or one it invented) is dropped.
# «до конца недели» keeps the model's deadline; dated today, it goes by the rule for undated lines.
_WEEK_RE = re.compile(r"(?<![а-яё])на\s+(?:этой\s+|следующей\s+|той\s+)?неделе(?![а-яё])", re.I)


def bare_when(text: str) -> bool:
    """Only a time or a date, no deed: an addition to an earlier message, never a card of its own."""
    return all(w.isdigit() or w in _WHEN_ONLY or _DAY_WORD_RE.fullmatch(w) for w in _words(text))


_URL_RE = re.compile(r"https?://\S+?(?=[.,;)]*(?:\s|$))")


def link_line(text: str) -> str | None:
    """The URL of a line that is only a link with a label («Ссылка на подключение: https://…»), else None."""
    m = _URL_RE.search(text)
    if m is None:
        return None
    rest = (text[:m.start()] + text[m.end():]).strip(" .,:;-–—()")
    if rest and not ("ссылк" in rest.lower() or text[:m.start()].rstrip().endswith(":")) or len(rest.split()) > 4:
        return None
    return m[0]


# A remark to the bot left in a plan topic: «ответь», «скажи, что завтра?», «ты не поправил…». Plan lines are
# his deeds in his own words; he talks to the bot in «бот», so these never become cards.
_TO_BOT_FIRST = {"ответь", "скажи", "объясни"}
_REMARK_LINES = 2  # a remark is a line or two; a plan with «сказать Ане, что ты придёшь» is still a plan
_YOU = {"ты", "тебя", "тебе", "тобой", "твой", "твоя", "твое", "твои", "твоего", "твоей"}
# The bot's own rendering of an item («лаба 2 · чт, 12 нояб», «дз · до пн, 26 окт»): pasted back, it is a quote.
_BOT_LINE_RE = re.compile(r"\s·\s(?:до\s)?(?:" + "|".join(WEEKDAY_SHORT) + r"),\s\d{1,2}\s(?:"
                          + "|".join(MONTH_SHORT) + r")\b")


def is_remark(lines: list[str]) -> bool:
    text = "\n".join(lines)
    if len(_BOT_LINE_RE.findall(text)) >= 2:
        return True
    words = _words(text)
    return bool(words) and len(lines) <= _REMARK_LINES and (words[0] in _TO_BOT_FIRST or bool(_YOU.intersection(words)))


# «закинь таску», «поставь задачу на сегодня»: he asks for a task; the request itself is no deed.
_ASK_TASK_RE = re.compile(r"(?<![а-яё])(?:закинь|поставь|добавь|запиши|создай)\s+(?:мне\s+)?"
                          r"(?:таск\w*|задач\w*)(?![а-яё])", re.I)
_ASK_WORDS = {"закинь", "поставь", "добавь", "запиши", "создай", "мне", "таску", "таск", "таски",
              "задачу", "задачи", "задачку", "на", "в", "сегодня", "завтра", "план"}
_DROPPABLE = {*_WHEN_ONLY, *_ASK_WORDS, "дд", "дедлайн", "срок"}


def _droppable(word: str) -> bool:
    """A word the model's title may leave out before the deed: a date, a day, a part of the day, the request."""
    return (word.isdigit() or word in _DROPPABLE or word in _PART_OF_DAY_WORDS
            or bool(_DAY_WORD_RE.fullmatch(word)))
_DD_RE = re.compile(r"(?<![а-яё])(?:дд|дедлайн\w*)(?![а-яё])", re.I)


def _not_a_deed(title: str, line: str, others: bool) -> bool:
    """A piece the model cut from a line that has its deed elsewhere: «+ тесты», «(+взять зарядку)», «закинь
    таску», «дд» of «отменить бронь, дд завтра вечером» (the term, not a deed)."""
    if not others:
        return False
    words = _words(title)
    if title.lstrip().startswith("+") or not words or all(_droppable(w) for w in words):
        return True
    at = line.lower().find(title.strip().lower())
    return at > 0 and line[:at].rstrip(" (").endswith("+")


_SPOKEN_RE = re.compile(r"(?<![\d.:])(\d{1,2})(?:[:.](\d{2}))?\s*(?:ч\w*\s+)?(утра|дня|вечера|ночи)\b", re.I)
_NOON = {"полдень": time(12), "полдня": time(12), "полночь": time(0)}


# «в десять утра», «к семи», «в три часа дня»
_HOUR_WORD_RE = re.compile(rf"\b(в|к|с|до|на)\s+({'|'.join(_HOUR_WORDS)})\b(\s+час\w*)?"
                           r"(?:\s+(утра|дня|вечера|ночи)\b)?(?:\s*[^\w\s]|\s+(\w+)|\s*$)")
# what stands after an hour and never after a count or a mark
_AFTER_HOUR = {"в", "во", "к", "ко", "с", "со", "у", "до", "на", "и", "или", "по", "из", "от", "за", "не", "мне",
               "надо", "нужно", "будет", "пойти", "сегодня", "завтра", "послезавтра"}


def _in_words(low: str) -> set[time]:
    """The hours said in words; with no part of the day both of them. «в два магазина» is a count and «на пять» a
    mark: with no «час» and no part of the day the hour is known by the word after it."""
    said: set[time] = set()
    for before, word, unit, part, after in _HOUR_WORD_RE.findall(low.replace("ё", "е")):
        alone = not after or after in _AFTER_HOUR or bool(
            _MEETING_RE.fullmatch(after) or _DAY_WORD_RE.fullmatch(after) or has_infinitive(after))
        if not part and (before == "на" or not (unit or alone)):
            continue
        hour = _HOUR_WORDS[word]
        if part:
            hour += 12 if part in ("дня", "вечера") and hour < 12 else -12 if hour == 12 and part != "дня" else 0
        said |= {time(hour)} if part else {time(hour), time((hour + 12) % 24)}
    return said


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
    if t in _in_words(low):
        return True
    text = normalize_times(text)
    hours = {str(t.hour), f"{t.hour:02d}"}
    if any(f"{h}{sep}{t.minute:02d}" in text for h in hours for sep in ":."):
        return True
    return t.minute == 0 and re.search(
        rf"(?<![\w.:])(?:(?:в|к|с|до)\s+0?{t.hour}(?![\d.:])|0?{t.hour}\s*ч(?![а-яё]))", text, re.I) is not None
