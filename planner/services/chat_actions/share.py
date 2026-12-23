"""«отправь группе лабу по стате»: an item of the plan shared with the groupmates, with «Да»."""

from __future__ import annotations

import re
from html import escape
from typing import TYPE_CHECKING

from planner.models import Item, ItemStatus
from planner.services import capture, share, subjects
from planner.services.chat_actions.base import Prepared, Proposed
from planner.services.chat_actions.done import _same_word, items_matched
from planner.services.chat_actions.drop import _tokens, covers
from planner.services.chat_actions.move import THIS_RE, THIS_WINDOW

if TYPE_CHECKING:
    from planner.context import AppContext

GROUPMATES_RE = re.compile(r"\bгрупп(?:а|е|ы|ой)\b", re.IGNORECASE)
# The words of the ask itself, never of the deed: «отправь», «скинь», «группе», «это», «пожалуйста»
ASK_RE = re.compile(r"\b(?:отправ\w*|скин\w*|кин\w*|закин\w*|перешл\w*|покаж\w*|групп\w*|пожалуйста|плиз|давай|"
                    r"тоже|ещ[её])\b", re.IGNORECASE)
SEVERAL = 3  # of the deeds his words fit, named in the answer


def _deed(words: str) -> list[str]:
    return _tokens(THIS_RE.sub(" ", ASK_RE.sub(" ", words)))


def _fits(want: list[str], item: Item, said: dict[str, str]) -> bool:
    """Every word is in the title, the subject or its abbreviations («лабу 2 по стате»: «лаба 2», subject
    «математическая статистика»); a number he said is the title's only one."""
    title, subject = _tokens(item.title), item.subject or ""
    numbers = {w for w in want if w.isdigit()}
    if numbers and numbers != {w for w in title if w.isdigit()}:
        return False
    short = " ".join(k for k, full in said.items() if subject and full.lower() == subject.lower())
    have = [*title, *_tokens(f"{subject} {short}")]
    return all(any(w == t if w.isdigit() else _same_word(w, t) for t in have) for w in want)


async def _found(ctx: AppContext, want: list[str]) -> list[Item]:
    """The deeds that can be shared and his words name, the nearest first."""
    if not any(len(w) >= 2 and not w.isdigit() for w in want):
        return []
    now, said = ctx.clock.now(), await subjects.glossary(ctx)
    found = [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE], topic="itmo")
             if share.can(i) and _fits(want, i, said)]
    return sorted(found, key=lambda i: abs((i.start_at - now).total_seconds()) if i.start_at else float("inf"))


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    """«Отправить группе? …» for the one study item his words name (the last receipt's on a bare «это»), or what to
    say instead. The word «группе» is in his own words, never the model's guess."""
    if not GROUPMATES_RE.search(question):
        return Prepared("Не понял, кому отправить. Напиши «отправь группе …».")
    if ctx.group_chat is None:
        return Prepared("Беседы с группой у меня нет.")
    if not await share.by_button(ctx):
        return Prepared("Твои дела из itmo и так уходят группе.")
    if THIS_RE.search(question) and not _deed(question):
        found = await capture.last_recorded(ctx, since=ctx.clock.now() - THIS_WINDOW)
    else:
        found = await _found(ctx, _deed(question)) or await _found(ctx, _deed(p.arg))
    if not found:  # a deed of another topic, named as ever
        found = [i for i in await items_matched(ctx, p.arg) if covers(p.arg, i.title)]
    if not found:
        return Prepared(f"Не нашёл в плане «{escape(p.arg)}». Напиши, как дело названо в плане.")
    study = [i for i in found if share.can(i)]
    if not study:
        return Prepared(f"Группе уходит только учёба — дела из itmo, а «{escape(found[0].title)}» не там.")
    fresh = [i for i in study if share.offered(i) and not share.marked(i)]
    if not fresh:
        return Prepared(f"«{escape(study[0].title)}» и так у группы.")
    if len(fresh) > 1:
        named = [capture.line(ctx, i, topic=False) + (f" ({escape(i.subject)})" if i.subject else "") for i in fresh]
        return Prepared("Подходят несколько:\n" + "\n".join(f"• {x}" for x in named[:SEVERAL])
                        + "\nНапиши, какое из них.")
    return Prepared(proposed=Proposed("share", str(fresh[0].id)),
                    closing=f"<b>Отправить группе?</b> {capture.line(ctx, fresh[0], topic=False)}")


async def apply(ctx: AppContext, p: Proposed) -> str:
    item = await ctx.items.get(int(p.arg))
    if item is None or not share.offered(item) or not await share.by_button(ctx):
        return "<i>уже закрыто или не в itmo</i>"
    if share.marked(item):
        return "<i>уже у группы</i>"
    if not await share.put(ctx, [item], True):
        return "<i>беседа не взяла, попробуй ещё раз</i>"
    return "✅ <i>теперь и у группы</i>"
