"""/subjects fix: his open study items get the names of his subjects — a report first,
then «Да»; one journal group, so /undo takes it all back."""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING

from planner.models import Item
from planner.services import subjects
from planner.services.chat_actions.base import Proposed

if TYPE_CHECKING:
    from planner.context import AppContext

TITLE = "Предметы открытых пунктов itmo"
NOTHING = f"{TITLE} в порядке: менять нечего."
LISTED = 25  # titles in one line of the report; a message holds 4096 characters


def _titles(items: list[Item], to: dict[int, str] | None = None) -> str:
    shown = [f"«{escape(i.title)}»" + (f" → {escape(to[i.id or 0])}" if to else "") for i in items[:LISTED]]
    return ", ".join(shown) + (f" и ещё {len(items) - LISTED}" if len(items) > LISTED else "")


async def report(ctx: AppContext) -> tuple[str, Proposed | None]:
    """What «Да» would change, without writing; no button when there is nothing to change."""
    found, shorts = await subjects.fixes(ctx), await subjects.shorts(ctx)
    lines = [f"<b>{TITLE}</b>"]
    if found.named:
        to = {i.id or 0: shorts.get(name, name) for i, name in found.named}
        lines.append(f"Поменяю {len(found.named)}: {_titles([i for i, _ in found.named], to)}")
    if found.cleared:
        lines.append(f"Уберу «null» у {len(found.cleared)}: {_titles(found.cleared)}")
    if found.unknown:
        lines.append(f"Не знаю у {len(found.unknown)}: {_titles(found.unknown)}")
    if not (found.named or found.cleared):
        return (NOTHING if not found.unknown else "\n".join([*lines, "Менять нечего."])), None
    return "\n".join(lines), Proposed("subjects_fix", "")


async def apply(ctx: AppContext, p: Proposed) -> str:
    found = await subjects.fixes(ctx)
    if not (found.named or found.cleared):
        return f"<i>{NOTHING}</i>"
    async with ctx.actions.group("subjects_fix") as g:
        for item, name in found.named:
            await g.save(item, item.copy(subject=name))
        for item in found.cleared:
            await g.save(item, item.copy(subject=None))
    cleared = f", убрал «null» у {len(found.cleared)}" if found.cleared else ""
    return f"✅ <i>предметы: поменял у {len(found.named)}{cleared} (вернуть: /undo)</i>"
