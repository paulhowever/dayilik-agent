"""Forum topic names -> stable roles the bot logic keys on."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

GENERAL_THREAD = 0  # topics table key for General (Telegram sends no thread id there)

KNOWN_ROLES = {
    "summary", "itmo", "gym", "work", "it", "docs", "fam", "me", "general", "rhythm",
    "yt", "eng", "lve", "check_list", "bot", "reminds", "feed",
}

ALIASES = {
    "study": "itmo",
    "итмо": "itmo",
    "учеба": "itmo",
    "учёба": "itmo",
    "ритм": "rhythm",
    "бот": "bot",
    "asks": "bot",
    "ask": "bot",
    "вопросы": "bot",
    "general": "general",
    "главное": "summary",
    "семья": "fam",
    "работа": "work",
    "документы": "docs",
    "спорт": "gym",
    "checklist": "check_list",
    "remind": "reminds",
    "напоминалки": "reminds",
    "лента": "feed",
    "сводки": "feed",
}

# The owner's plan topics: the bot never posts there, whatever the setting quiet_topics says, except its one live
# plan message in each (features/board), sent inside plan_post(role) and edited in place since.
HARD_QUIET = frozenset({"summary", "itmo"})
# Topics the bot does not read (all but summary, itmo, the feed, «бот» and rhythm): a message there is not stored,
# parsed, transcribed or routed. Items filed there stay where they are,
# and news from «бот» may still be filed there (capture reads «бот», not the topic).
UNREAD_ROLES = frozenset({"it", "work", "me", "gym", "fam"})
# Never a target of the bot's sends, whatever quiet_topics says: the plan topics, docs (no access at all) and the
# topics it does not read.
ALWAYS_QUIET = HARD_QUIET | {"docs"} | UNREAD_ROLES
PLAN_POST: ContextVar[str | None] = ContextVar("plan_post", default=None)


@contextmanager
def plan_post(role: str) -> Iterator[None]:
    """Inside: one SendMessage into this quiet topic goes through QuietTopics (the board's own message)."""
    token = PLAN_POST.set(role)
    try:
        yield
    finally:
        PLAN_POST.reset(token)


# The groupmates' chat (GROUP_CHAT_ID) gets only the study layer: a send there goes out only inside group_post(),
# which the group feature (its gate handlers, the relay) and services/groupchat set; any other is dropped (bot/quiet).
GROUP_POST: ContextVar[bool] = ContextVar("group_post", default=False)


@contextmanager
def group_post() -> Iterator[None]:
    """Inside: sends to the groupmates' chat go out (the study layer's own paths only)."""
    token = GROUP_POST.set(True)
    try:
        yield
    finally:
        GROUP_POST.reset(token)
# Topics a plan item may live in: a line the model files elsewhere (docs, reminds, a chat) would be hidden from the
# board, the assistant and the summaries, so the parser and the capture only ever pick one of these.
PLAN_ROLES = ("summary", "itmo", "gym", "work", "it", "fam", "me")
# Items the bot adds that are not the owner's plan (matches): never counted, praised, drafted or asked about.
NON_PLAN_TOPICS = frozenset({"sport"})
# Chats with the bot, never plan lines: the «бот» topic, his private chat with the bot and the feed («лента»: the
# bot's summaries; what he writes there is answered as in «бот»).
CHAT_ROLES = frozenset({"bot", "private", "feed"})

# Topics whose messages are free-form notes: the whole message is one note the bot remembers (no tasks).
# it / work: ideas and improvements, vacancies; me: own ideas and wishes. The «бот» chat can develop them.
NOTE_ROLES = {"me", "it", "work"}
# The rule is a white list: only these are read. A
# topic named without an alias («Зал») or one the bot never learned (role None) is not read at all.
READ_ROLES = frozenset({"summary", "itmo", "rhythm"}) | CHAT_ROLES
# Topics whose content never reaches an LLM.
NO_LLM_ROLES = {"docs"}
# Topics the bot does not touch at all: not stored, not parsed, not indexed.
# docs: the owner's documents — the bot has no access to them at all; reminds: his store of things to look at later.
IGNORED_ROLES = {"yt", "eng", "lve", "check_list", "docs", "reminds"}


def reads(role: str | None) -> bool:
    """The bot reads a message in this topic (see READ_ROLES)."""
    return role in READ_ROLES


def topic_role(name: str) -> str:
    """'itmo (study)' -> 'itmo', 'check list' -> 'check_list', 'ритм' -> 'rhythm'."""
    base = re.sub(r"\(.*?\)", " ", name).strip().lower()
    base = re.sub(r"[^\w\s-]", " ", base)
    base = re.sub(r"\s+", " ", base).strip()
    if not base:
        return "general"
    slug = base.replace(" ", "_")
    if slug in KNOWN_ROLES:
        return slug
    if base in ALIASES:
        return ALIASES[base]
    for word in base.split(" "):  # "Реквизиты и документы" -> docs
        if word in KNOWN_ROLES:
            return word
        if word in ALIASES:
            return ALIASES[word]
    return slug


def thread_key(thread_id: int | None) -> int:
    return GENERAL_THREAD if thread_id is None else thread_id


def thread_from_key(key: int | None) -> int | None:
    return None if not key else key
