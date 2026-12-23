"""The owner's lists: /users and the pages of the blocked people (planner/services/access/__init__.py holds the
texts and the facade)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardMarkup

from planner.repo.users import User
from planner.services.access import BLOCKED_HEAD, BLOCKED_PAGE, NOT_LOADED, USERS_HEAD, _iso, kb, who
from planner.services import layer_ask
from planner.storage import log_tag

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.access import Access

log = logging.getLogger("planner.services.access")


def since_day(user: User) -> str:
    """«dd.mm» of his latest step (agreed, decided on, asked), or "" without one: /users and the Mini App's «Люди»."""
    since = _iso(user.consent_at or user.decided_at or user.requested_at)
    return f"{since:%d.%m}" if since else ""


async def month_tokens(acc: Access, uid: int) -> int | None:
    """His tokens since the 1st, from his own base; None while his context is not up."""
    ctx = acc.tenants.get(uid)
    if ctx is None:
        return None
    today = acc.main.clock.today()
    return sum(p + c for p, c in (await ctx.usage.tokens_between(today.replace(day=1), today)).values())


async def person_buttons(ctx: AppContext | None) -> list[tuple[str, str]]:
    """The features' buttons for his /users row (ctx.person_buttons); a failing one is a log line, not the list."""
    if ctx is None:
        return []
    found = []
    for hook in ctx.person_buttons:
        try:
            button = await hook(ctx)
        except Exception:
            log.exception("a /users button failed for %s", log_tag(ctx.owner.id))
            continue
        if button is not None:
            found.append(button)
    return found


async def users_view(acc: Access) -> tuple[str, InlineKeyboardMarkup | None]:
    head = [] if acc.loaded else [NOT_LOADED]
    if not acc.users:
        return "\n".join([*head, "Кроме тебя в планере никого. Заявки приходят сюда карточками."]), None
    lines = [f"{USERS_HEAD}: {await acc.places_left()} из {await acc.main.kv.get('max_users')} (с тобой)", *head]
    rows: list[list[tuple[str, str]]] = []
    room = await acc.places_left() > 0
    blocked = 0
    for user in list(acc.users.values()):  # a stranger's /start may add a row while one line awaits
        day = f"с {since}" if (since := since_day(user)) else ""
        label = user.name[:12] or str(user.user_id)
        if user.status == "approved":
            used = await month_tokens(acc, user.user_id)
            tokens = "" if used is None else f", {used // 1000}k токенов за месяц"
            ctx = acc.tenants.get(user.user_id)
            state = "в планере" if user.consent_at else "ещё не согласился"
            lines.append(f"• {who(user)} — {state} {day}{tokens}")
            consent = _iso(user.consent_at)
            usage = await ctx.metrics.guest_lines(consent=consent) if ctx is not None else []
            lines += [f"   {line}" for line in usage]
            lines += [f"   {line}" for line in await layer_ask.owner_lines(ctx)]  # his open requests
            rows.append([(f"Отозвать {label}", f"acc:rv:{user.user_id}"),
                         ("…и стереть", f"acc:wp:{user.user_id}")])
            rows += [[(f"{text} {label}", data)] for text, data in await person_buttons(ctx)]
        elif user.status == "pending":
            lines.append(f"• {who(user)} — ждёт решения {day}")
            let_in = (f"Пустить {label}", f"acc:ok:{user.user_id}") if room \
                else (f"мест нет ({label})", f"acc:full:{user.user_id}")
            rows.append([let_in, ("Отклонить", f"acc:no:{user.user_id}"),
                         ("🚫", f"acc:ban:{user.user_id}")])
        elif user.left_himself:  # his own /forget, the wipe failed: nothing to bring back
            lines.append(f"• {who(user)} — удаляется по его /forget")
        elif user.revoked_at:  # his folder waits 30 days: «Разблокировать» brings him back
            lines.append(f"• {who(user)} — отозван, данные ещё на месте")
            rows.append([(f"Разблокировать {label}", f"acc:ub:{user.user_id}")])
        else:
            blocked += 1
    if blocked:
        lines.append(f"🚫 заблокированы: {blocked}")
        rows.append([(f"Заблокированные ({blocked})", "acc:bl:0")])
    return "\n".join(lines), kb(*rows) if rows else None


def blocked(acc: Access) -> list[User]:
    found = [u for u in acc.users.values() if u.status == "blocked" and not u.revoked_at]
    return sorted(found, key=lambda u: u.decided_at or u.requested_at, reverse=True)


async def blocked_view(acc: Access, page: int) -> tuple[str, InlineKeyboardMarkup]:
    people = acc._blocked()
    pages = max(1, -(-len(people) // BLOCKED_PAGE))
    page = min(max(page, 0), pages - 1)
    shown = people[page * BLOCKED_PAGE:(page + 1) * BLOCKED_PAGE]
    lines = [f"{BLOCKED_HEAD}: {len(people)}" + (f", стр. {page + 1} из {pages}" if pages > 1 else "")]
    rows: list[list[tuple[str, str]]] = []
    for user in shown:
        until = _iso(user.blocked_until)
        lines.append(f"• {who(user)} — " + (f"до {until:%d.%m}" if until else "навсегда"))
        rows.append([(f"Разблокировать {user.name[:12] or user.user_id}", f"acc:ub:{user.user_id}")])
    nav = [("←", f"acc:bl:{page - 1}")] if page > 0 else []
    nav.append(("к /users", "acc:us:0"))
    if page + 1 < pages:
        nav.append(("→", f"acc:bl:{page + 1}"))
    rows.append(nav)
    return "\n".join(lines), kb(*rows)
