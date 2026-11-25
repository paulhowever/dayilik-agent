"""«отправь группе лабу по стате»: an item of the plan shared with the groupmates, with «Да»."""

from __future__ import annotations

import re
from html import escape
from typing import TYPE_CHECKING

from planner.services import capture, share
from planner.services.chat_actions.base import Prepared, Proposed
from planner.services.chat_actions.done import items_matched
from planner.services.chat_actions.drop import covers
from planner.services.chat_actions.move import THIS_RE, THIS_WINDOW

if TYPE_CHECKING:
    from planner.context import AppContext

GROUPMATES_RE = re.compile(r"\bгрупп(?:а|е|ы|ой)\b", re.IGNORECASE)


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    if not GROUPMATES_RE.search(question):
        return Prepared("Не понял, кому отправить. Напиши «отправь группе …».")
    if ctx.group_chat is None:
        return Prepared("Беседы с группой у меня нет.")
    if not await share.by_button(ctx):
        return Prepared("Твои дела из itmo и так уходят группе.")
    found = [i for i in await items_matched(ctx, p.arg) if covers(p.arg, i.title)]
    if THIS_RE.search(question):
        last = await capture.last_recorded(ctx, since=ctx.clock.now() - THIS_WINDOW)
        if last and (not found or last[0].id in {i.id for i in found}):
            found = last
    if not found:
        return Prepared(f"Не нашёл в плане «{escape(p.arg)}». Напиши, как дело названо в плане.")
    study = [i for i in found if share.can(i)]
    if not study:
        return Prepared(f"Группе уходит только учёба — дела из itmo, а «{escape(found[0].title)}» не там.")
    item = next((i for i in study if not share.marked(i)), None)
    if item is None:
        return Prepared(f"«{escape(study[0].title)}» и так у группы.")
    return Prepared(proposed=Proposed("share", str(item.id)),
                    closing=f"<b>Отправить группе?</b> {capture.line(ctx, item, topic=False)}")


async def apply(ctx: AppContext, p: Proposed) -> str:
    item = await ctx.items.get(int(p.arg))
    if item is None or not share.can(item) or not await share.by_button(ctx):
        return "<i>уже закрыто или не в itmo</i>"
    if share.marked(item):
        return "<i>уже у группы</i>"
    await share.share(ctx, [item], share.GROUPMATES)
    return "✅ <i>теперь и у группы</i>"
