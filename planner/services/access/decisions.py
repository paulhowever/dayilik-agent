"""The owner's decisions on a person: let in, reject, ban, revoke (and wipe), unblock; starting his context, the
welcome after «Согласен» and the wizard's one message (planner/services/access/__init__.py holds the texts of access,
the facade takes the locks)."""

from __future__ import annotations

import asyncio
import logging
import shutil
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from aiogram.exceptions import TelegramBadRequest, TelegramEntityTooLarge
from aiogram.types import InlineKeyboardMarkup

from planner.services.access import (
    KEEP_DAYS,
    NO_PLACE,
    NOT_LOADED,
    REJECT_DAYS,
    REJECTED,
    RESTORED,
    REVOKED,
    TERMS,
    NEWS_OF,
    TERMS_SEEN,
    WIPED,
    entry,
    setup,
    wizard,
)
from planner.services import people_stats
from planner.services.hints import WELCOMED_DAY
from planner.services.notify import QUEUED, in_quiet_hours
from planner.storage import USERS, log_tag
from planner.text.schedule import hhmm

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.access import Access

log = logging.getLogger("planner.services.access")

# after «Согласен»: two paragraphs; {time}: his morning. Consent in the app:
# «Настроить утро» under it until «Готово»; then (and at once after consent in the chat) the same welcome comes again
# with the summary under its first line and how to change things at its end (`done_text`)
WELCOME = ("Готово, это твой планер. Пиши сюда как в «Избранное»: «сдать отчёт до пятницы», «напомни в 18:00 "
           "позвонить», фото расписания. Покажу, что записал; не то понял — жми «Не то».\n\n"
           "Каждое утро в {time} пришлю план дня.")
WELCOME_HEAD = WELCOME.split(". ", 1)[0] + "."  # «Готово, это твой планер.»: the summary goes under it
CHANGE_APP = "Поменять — кнопка daylik внизу или словами: «утро в 8»."
CHANGE_WORDS = "Поменять — словами: «утро в 8»."
TUNED = setup.TUNED
ASSETS = Path(__file__).parents[2] / "assets"
# what the welcome comes in, best first: (the port's method, the file); then plain text
COVERS = (("send_animation", "welcome.mp4"), ("send_photo", "welcome.jpg"))


async def decide(acc: Access, uid: int, action: str) -> tuple[str | None, str]:
    if not acc.loaded:
        return None, NOT_LOADED
    user = acc.users.get(uid)
    if user is None or user.status != "pending":
        return None, "заявки уже нет"
    now = acc.now()
    stamp = f"{now:%d.%m %H:%M}"
    if action == "ok":
        async with acc._places:
            if await acc.places_left() <= 0:
                return None, NO_PLACE
            acc.users[uid] = await acc.repo.decide(uid, "approved", acc.owner_id, now)
        log.info("access granted to %s", log_tag(uid))
        await entry.request_done(acc, uid)  # «заявка ушла» goes first, then the short «пустили»
        await entry.invite(acc, uid)
        return f"✅ пустил {stamp}", "пустил"
    if action == "no":
        acc.users[uid] = await acc.repo.decide(uid, "blocked", acc.owner_id, now,
                                               until=now + timedelta(days=REJECT_DAYS))
        await acc._tell(uid, REJECTED)
        await entry.request_done(acc, uid)
        await _take_button(acc, uid)
        return f"❌ отклонено {stamp}", "отклонил"
    if action == "ban":
        acc.users[uid] = await acc.repo.decide(uid, "blocked", acc.owner_id, now)
        await _take_button(acc, uid)
        return f"🚫 навсегда {stamp}", "больше не услышишь"
    return None, NO_PLACE if action == "full" else ""


async def _take_button(acc: Access, uid: int) -> None:
    """The door's button goes with the request: back to the default menu."""
    from planner.webapp import menu

    await menu.take(acc.main, uid)


async def revoke(acc: Access, uid: int, *, wipe: bool) -> str:
    user = acc.users.get(uid)
    if user is None or user.status != "approved":
        return "его уже нет в планере"
    if user.consent_at is None:  # let in but never agreed: no data, nothing to keep for 30 days
        acc.users[uid] = await acc.repo.decide(uid, "blocked", acc.owner_id, acc.now())
        old = await acc.repo.take_request_line(uid)  # «пустили»: its live buttons go, his next request must not
        if old is not None:  # delete a message that is no longer his to see
            await entry.drop(acc, uid, old)
        await entry.invite_closed(acc, uid)
        await _take_button(acc, uid)
        return "отозвал: он ещё не начинал"
    await people_stats.note_gone(acc, uid)
    await acc.tenants.remove(uid)
    acc.users[uid] = await acc.repo.revoke(uid, acc.owner_id, acc.now())
    log.info("access revoked for %s (wipe=%s)", log_tag(uid), wipe)
    menu = acc.main.extras.get("webapp:menu")  # planner/webapp/menu.MENU: the Mini App button goes
    if menu is not None:
        await menu.reset(uid)
    if wipe:
        if not await acc._wipe(uid):
            await acc._tell(uid, REVOKED)
            return f"отозвал, но папку стереть не вышло: удалится через {KEEP_DAYS} дней"
        acc.users[uid] = await acc.repo.purged(uid)
        await acc._tell(uid, WIPED)
        return "отозвал и стёр"
    await acc._tell(uid, REVOKED)
    await acc._send_export(uid)
    return f"отозвал: данные удалятся через {KEEP_DAYS} дней"


async def unblock(acc: Access, uid: int) -> str:
    if not acc.loaded:
        return NOT_LOADED
    user = acc.users.get(uid)
    if user is None or user.status != "blocked":
        return "он не заблокирован"
    if user.left_himself:  # he asked to delete everything: never reopened, the daily job retries the folder
        return "он сам попросил всё удалить: папку сотру ночью, потом он сможет вернуться через /start"
    if user.revoked_at is not None and user.consent_at is not None and acc._folder(uid).exists():
        async with acc._places:
            if await acc.places_left() <= 0:
                return NO_PLACE
            acc.users[uid] = await acc.repo.restore(uid)
        ctx = await acc._start_or_report(uid)
        if ctx is not None:
            await acc._tell(uid, RESTORED)
            await acc._resume(ctx)
            from planner.webapp import menu

            await menu.place(acc.main, uid)  # he agreed before: his button is back at once
        return "вернул"
    await acc.repo.delete(uid)  # never let in, or nothing left: he may ask again
    acc.users.pop(uid, None)
    return "разблокировал: может снова подать заявку"


async def wipe(acc: Access, uid: int) -> bool:
    if uid == acc.owner_id:  # never the owner's: his data is only ever moved, by hand
        raise ValueError("refusing to delete the owner's folder")
    folder = acc._folder(uid)
    if folder.parent.name != USERS or folder.name != str(uid):
        raise ValueError(f"unexpected folder {folder}")
    if folder.exists():
        try:
            await asyncio.to_thread(shutil.rmtree, folder)
        except OSError as exc:
            log.error("could not remove the folder of %s (%s)", log_tag(uid), type(exc).__name__)
            await acc._owner_line(f"не смог стереть папку {log_tag(uid)}: {type(exc).__name__}, проверь на сервере")
            return False
    if acc.main.tenants is not None:  # his tokens today stay in the group's day, without his id
        await acc.main.tenants.forgot(uid)
    return True


async def start_or_report(acc: Access, uid: int) -> AppContext | None:
    from planner.packs import guest_jobs

    found = acc.tenants.get(uid)
    if found is not None:
        return found
    ctx = None
    try:
        ctx = await acc.open_tenant(uid)
        ctx.access = acc
        acc.tenants.add(ctx)
        await acc.tenants.schedule(ctx, guest_jobs(ctx.features))
        return ctx
    except Exception:
        log.exception("could not start %s", log_tag(uid))
        if ctx is not None:
            if acc.tenants.get(uid) is ctx:
                await acc.tenants.remove(uid)
            else:
                await ctx.db.close()
        await acc._owner_line(f"⚠️ планер {uid} не запустился — подробности в логах")
        return None


async def welcome(acc: Access, ctx: AppContext, *, app: bool) -> None:
    """Right after «Согласен». In the app: the setup is open, the welcome has «Настроить утро» — nothing else
    until «Готово», a deed he writes meanwhile gets its receipt. In the chat: no setup, the one welcome with the
    summary of the defaults (go_on)."""
    uid = ctx.owner.id
    if uid is None:
        return
    await ctx.kv.set(WELCOMED_DAY, ctx.clock.today().isoformat())
    await (setup.begin(ctx) if app else setup.in_chat(ctx))
    await go_on(acc, ctx)


async def hello(ctx: AppContext) -> str:
    return WELCOME.replace("{time}", str(await ctx.kv.get("morning_time") or "10:00"))


async def done_text(ctx: AppContext, *, app: bool) -> str:
    """The welcome once the setup is over: the summary of his settings under its first line, how to change them at
    its end (the «daylik» button only when the app has an address)."""
    text = (await hello(ctx)).replace(f"{WELCOME_HEAD} ", f"{WELCOME_HEAD}\n{await setup.summary(ctx)}\n\n", 1)
    return f"{text}\n{CHANGE_APP if app else CHANGE_WORDS}"


async def _tune_markup(acc: Access) -> InlineKeyboardMarkup | None:
    """«Настроить утро»: the app at its current address; none without one (the menu's «daylik» is still there)."""
    from planner.webapp import menu

    url = await menu.current_url(acc.main.settings)
    return menu.open_markup(url, text=menu.TUNE_TEXT) if url else None


async def _greet(acc: Access, ctx: AppContext, text: str, markup: InlineKeyboardMarkup | None, *,
                 resumed: bool) -> bool:
    """The welcome: the animation with these words as its caption and the button under it; no file or Telegram refuses
    it — the picture, then the text. After a restart in his quiet hours it waits as text (the outbox holds no media).
    Any other failure ends it (what was sent may have reached him: no second copy), go_on brings it later."""
    uid = ctx.owner.id
    if uid is None or (resumed and in_quiet_hours(ctx.clock.now(), await ctx.kv.get("quiet_hours"))):
        return await _as_text(acc, ctx, text, markup, resumed=resumed)
    caption = await acc.named_text(text)
    for method, name in COVERS:
        try:
            data = (ASSETS / name).read_bytes()
            msg_id = await getattr(acc.main.tg, method)(data, filename=name, caption=caption, kb=markup, chat_id=uid)
            await entry.replace(acc, ctx, "welcome", msg_id)  # a lost one sent again: the copy before goes
            return True
        except (OSError, TelegramBadRequest, TelegramEntityTooLarge) as exc:
            log.warning("%s did not go to %s (%s)", name, log_tag(uid), type(exc).__name__)
        except Exception as exc:  # noqa: BLE001 - e.g. Forbidden, the network
            log.warning("could not write to %s (%s)", log_tag(uid), type(exc).__name__)
            return False
    return await _as_text(acc, ctx, text, markup, resumed=resumed)


async def _as_text(acc: Access, ctx: AppContext, text: str, markup: InlineKeyboardMarkup | None, *,
                   resumed: bool) -> bool:
    sent, msg_id = await wizard.deliver(acc, ctx, text, markup, resumed=resumed)
    await entry.replace(acc, ctx, "welcome", msg_id)
    return sent


async def go_on(acc: Access, ctx: AppContext, *, resumed: bool = False) -> None:
    """What he waits for at his step, unless it is on his screen already (the chat asks nothing). While the setup
    is open — the welcome with «Настроить утро»; one midway through the old chat wizard gets it once, in
    place of the wizard's message. Once it is over — the welcome with the summary in place of
    that one, and his first morning. One that did not go out (Telegram refused, the process died) goes at his next
    /start or a restart (resumed). Nothing for a guest from before the wizard."""
    async with wizard.lock(ctx):
        step = await ctx.kv.get(wizard.WIZARD)
        if step is None:
            return
        if step != wizard.DONE:
            if step != wizard.BEGIN:  # on a question of the old wizard: its answers are settings, the rest is the app's
                log.info("the old wizard of %s moves to the app (was %s)", log_tag(ctx.owner.id), step)
                await ctx.kv.set(wizard.WIZARD, wizard.BEGIN)
            if await ctx.kv.get(wizard.ASKED) == TUNED:
                return
            markup = await _tune_markup(acc)
            sent = await _greet(acc, ctx, await hello(ctx), markup, resumed=resumed)
            if not sent and markup is not None:  # Telegram may refuse the button (non-https address): the words go
                markup = None
                sent = await _greet(acc, ctx, await hello(ctx), None, resumed=resumed)
            if sent and ctx.owner.id is not None:  # the menu job moves its button when the address changes
                from planner.webapp import menu

                menu.remember(acc.main, ctx.owner.id, (await ctx.kv.get(entry.ENTRY) or {}).get("welcome"), markup)
            mark = TUNED
        else:
            if await ctx.kv.get(wizard.ASKED) == wizard.DONE:
                return
            sent = await _finish(acc, ctx, resumed=resumed)
            mark = wizard.DONE
        if sent:
            await ctx.kv.set(wizard.ASKED, mark)


async def _finish(acc: Access, ctx: AppContext, *, resumed: bool) -> bool:
    """The setup is over: the welcome again, now with the summary and how to change things, in place of the one
    with «Настроить утро» (entry.replace); then his first morning when he has a deed. False when it failed."""
    if not await _greet(acc, ctx, await done_text(ctx, app=await _app(acc)), None, resumed=resumed):
        return False
    return await _morning(ctx)


async def _app(acc: Access) -> bool:
    """The Mini App has an address now: the summary may name its «daylik» button."""
    from planner.webapp import menu  # the address as /help sees it

    return await menu.current_url(acc.main.settings) is not None


async def _morning(ctx: AppContext) -> bool:
    """His first morning, on the day of his «Согласен», when he has a deed; False when it failed."""
    if not await ctx.items.open_items():
        return True
    morning = next((j for f in ctx.features for j in f.jobs() if j.id == "proactive.morning"), None)
    # answered on another day: the scheduled morning of that day is his, none on top of it
    if morning is None or await ctx.kv.get(WELCOMED_DAY) != ctx.clock.today().isoformat() \
            or quiet_till_another_day(ctx.clock.now(), await ctx.kv.get("quiet_hours")):
        return True
    try:
        await morning.func(ctx)
    except Exception:
        log.exception("the first morning failed for %s", log_tag(ctx.owner.id))
        return False
    return True


def quiet_till_another_day(now: datetime, spec: str) -> bool:
    """«Согласен» late in the evening, inside quiet hours (spec like '23:30-08:00') that end the next day: a first
    morning queued now would go out then for a day that is over. None is queued; the next scheduled one is his
    first. After midnight (they end the same day) it waits in the outbox and is that day's."""
    return in_quiet_hours(now, spec) and now.timetz().replace(tzinfo=None) >= hhmm(spec.split("-")[1])


async def resume(acc: Access, ctx: AppContext) -> None:
    """The wizard's lost question and the features' resume steps: a failing one is a log line, the rest still run."""
    for step in (partial(go_on, acc, resumed=True), partial(tell_terms, acc), *ctx.resume):
        try:
            await step(ctx)
        except Exception:
            log.exception("a resume step failed for %s", log_tag(ctx.owner.id))


async def tell_terms(acc: Access, ctx: AppContext) -> None:
    """He agreed before the terms' last change: the line of each change since (NEWS_OF), in one message, once;
    never a new «Согласен». Said once it went or waits out his quiet hours in his outbox; over
    his daily limit or refused, the next start tries again."""
    seen = int(await ctx.kv.get(TERMS_SEEN) or 0)
    if seen >= TERMS:
        return
    news = "\n\n".join(line for version, line in sorted(NEWS_OF.items()) if version > seen)
    _, why = await ctx.notifier.send_why("terms", await acc.named_text(news), topic="bot")
    if why in (None, QUEUED):
        await ctx.kv.set(TERMS_SEEN, TERMS)
