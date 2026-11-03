
from __future__ import annotations

import asyncio
import io
import logging
import shutil
import sqlite3
import tempfile
import time
import zipfile
from collections.abc import Awaitable, Callable
from contextlib import closing
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.db import Database
from planner.repo.users import User, UsersRepo
from planner.storage import DB_NAME, USERS, log_tag, user_dir

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.tenants import Tenants

log = logging.getLogger(__name__)

COMMON_DB = "common.db"
THROTTLE = 600.0  # seconds between two answers to the same stranger
OPEN_MAX = 3  # requests waiting for the owner at once
DAILY_MAX = 10  # new requests a day
REJECT_DAYS = 30  # «Отклонить»: he may ask again after this
KEEP_DAYS = 30  # a revoked person's folder stays this long («Разблокировать» brings it back)
INACTIVE_DAYS = 90  # no message this long: his folder goes (a warning WARN_BEFORE days earlier)
WARN_BEFORE = 7
DROPPED = "state:access_dropped"  # {"day": ISO, "n": requests turned away that day}, reported the next day
DAILY_TIME = "10:00"
USERS_HEAD = "Свободных мест"  # the first words of /users: the buttons under it redraw the list, not a card
BLOCKED_HEAD = "Заблокированы"  # the first words of the blocked list (acc:bl:<page>)
BLOCKED_PAGE = 20  # rows of the blocked list per message: /users itself shows them as a count
OLD_GUESTS = "state:allowed_users_moved"  # ALLOWED_USERS turned into requests once, not after every /forget

# {owner}: the owner_name setting, one form of it (blank: «владелец»), so every text names him in the nominative
REQUEST_SENT = "…"
ALREADY = "…"
CLOSED = "сейчас заявки не принимаются"
ASK_START = "напиши /start, чтобы попросить доступ"
REJECTED = "{owner} пока не пустил"
NO_PLACE = "мест нет: сначала кого-то отозвать в /users"
BROKEN = "у тебя бот пока не запустился, {owner} уже знает"
NOT_LOADED = "таблица доступа не загрузилась: перезапусти бота"
FORGETTING = "уже удаляю"
FORGET_ASK = ("…"
              "…")
CONSENT = (
    "…"
    "…"
    "…"
    "…"
    "…"
    "Согласен — жми кнопку, без неё бот молчит."
)
AGREED = CONSENT.rsplit("\n\n", 1)[0] + "\n\n✅ согласен"
WELCOME = ("…"
           "…")
REVOKED = "{owner} закрыл доступ. Твои данные удалятся через 30 дней, архив — ниже."
WIPED = "{owner} закрыл доступ, твои данные удалены."
RESTORED = "{owner} снова открыл доступ: всё на месте."
FORGOTTEN = "Всё удалил. Захочешь вернуться — /start."
FORGOTTEN_REVOKED = "Всё удалил."
NOT_WIPED = "Удалить файлы сразу не вышло, {owner} уже знает и удалит их сам."
INACTIVE_WARNING = ("Ты не писал боту почти три месяца: через 7 дней удалю твои данные. Напиши что-нибудь, "
                    "чтобы остаться; /export — архив.")
OWNER_WORD = "владелец"


def named(text: str, name: str) -> str:
    """A text with the owner's name in it (blank: «владелец»), capitalized when it starts the text."""
    said = text.replace("{owner}", name or OWNER_WORD)
    return said[:1].upper() + said[1:] if text.startswith("{owner}") else said


INACTIVE_GONE = "Три месяца тишины: твои данные удалены. Захочешь вернуться — /start."


def kb(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in row]
                                                 for row in rows])


def who(user: User) -> str:
    name = escape(user.name) if user.name else "без имени"
    return f"<b>{name}</b>" + (f" @{escape(user.username)}" if user.username else "")


def _iso(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def export_bytes(folder: Path) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive, tempfile.TemporaryDirectory() as tmp:
        base = folder / DB_NAME
        if base.exists():
            copy = Path(tmp) / DB_NAME
            with closing(sqlite3.connect(base)) as src, closing(sqlite3.connect(copy)) as dest:
                src.backup(dest)
            archive.write(copy, DB_NAME)
        for path in sorted(folder.rglob("*")):
            if path.is_file() and path.name not in (DB_NAME, f"{DB_NAME}-wal", f"{DB_NAME}-shm"):
                archive.write(path, path.relative_to(folder).as_posix())
    return out.getvalue()


class Access:
    def __init__(self, main: AppContext, db: Database, *,
                 open_tenant: Callable[[int], Awaitable[AppContext]],
                 member: Callable[[int], Awaitable[bool | None]] | None = None) -> None:
        self.main = main
        self.repo = UsersRepo(db)
        self.open_tenant = open_tenant  # builds his context (build_tenant with his own BotMessenger)
        self.member = member  # is he in the groupmates' chat (getChatMember); None: not checked
        self.users: dict[int, User] = {}
        self._told: dict[int, float] = {}
        self._seen: dict[int, date] = {}
        self._locks: dict[int, asyncio.Lock] = {}  # one decision per person at a time (a double tap)
        self._places = asyncio.Lock()  # the places are a shared count: check and take them in one go
        self._forgetting: set[int] = set()  # a second «Да, удалить всё» answers at once instead of queueing
        self.loaded = False  # load() failed: nobody is let in or decided on (an empty table is no ban list)

    def _lock(self, uid: int) -> asyncio.Lock:
        return self._locks.setdefault(uid, asyncio.Lock())

    # --- state ---

    @property
    def tenants(self) -> Tenants:
        if self.main.tenants is None:
            raise RuntimeError("the owner's context has no tenants registry")
        return self.main.tenants

    @property
    def owner_id(self) -> int | None:
        return self.main.owner.id

    def now(self) -> datetime:
        return self.main.clock.now()

    async def load(self) -> None:
        await self.repo.setup()
        self.users = {u.user_id: u for u in await self.repo.all()}
        self.loaded = True
        if not await self.main.kv.get(OLD_GUESTS):  # once: after it a /forget or an unblock is final
            for uid in sorted(self.main.settings.guest_ids):
                if uid != self.owner_id and uid not in self.users:  # the old guests: the owner decides with buttons
                    self.users[uid] = await self.repo.request(uid, "", None, self.now())
                    try:
                        await self._card(self.users[uid], note="был в ALLOWED_USERS")
                    except Exception:  # the row is there, /users shows it; the active people must still start
                        log.exception("the card of an old guest was not sent")
            await self.main.kv.set(OLD_GUESTS, True)
        for user in list(self.users.values()):
            if user.active and user.revoked_at is None:
                await self._start_or_report(user.user_id)

    async def places_left(self) -> int:
        taken = 1 + sum(1 for u in self.users.values() if u.status == "approved")
        return int(await self.main.kv.get("max_users") or 0) - taken

    def _throttled(self, uid: int) -> bool:
        now = time.monotonic()
        if now - self._told.get(uid, -THROTTLE) < THROTTLE:
            return True
        self._told[uid] = now
        return False

    async def _tell(self, uid: int, text: str, *, markup: InlineKeyboardMarkup | None = None) -> int | None:
        """A message to his private chat; he may have blocked the bot: then a log line, nothing else."""
        try:
            return await self.main.tg.send(await self._named(text), chat_id=uid, kb=markup)
        except Exception as exc:  # noqa: BLE001 - e.g. Forbidden: he blocked the bot
            log.warning("could not write to %s (%s)", log_tag(uid), type(exc).__name__)
            return None

    async def _named(self, text: str) -> str:
        return named(text, str(await self.main.kv.get("owner_name") or ""))

    async def _owner_line(self, text: str) -> None:
        try:
            await self.main.tg.send(text, thread_id=await self.main.bot_thread())
        except Exception:  # noqa: BLE001 - a bonus line
            log.warning("could not send an access line to the owner")

    async def _refresh(self, uid: int) -> None:
        user = await self.repo.get(uid)
        if user is None:
            self.users.pop(uid, None)
        else:
            self.users[uid] = user


    async def outsider(self, user: Any, text: str | None) -> None:
        """A private message from someone who is not the owner and not an active person."""
        if getattr(user, "is_bot", False):
            return
        async with self._lock(user.id):  # two quick /start are one request, not two cards
            await self._outsider(user, text)

    async def _outsider(self, user: Any, text: str | None) -> None:
        uid = user.id
        if not self.loaded:  # the table did not load: a ban may be in it, so no request and no write
            if not self._throttled(uid):
                await self._tell(uid, CLOSED)
            return
        now = self.now()
        known = self.users.get(uid)
        words = (text or "").split()
        command = words[0].split("@")[0] if words else ""
        if known is not None and known.revoked_at is not None and command in ("/export", "/forget"):
            await self._revoked_exit(uid, command)  # the consent promised /forget; the 30 days keep his data
            return
        if known is not None and known.blocked_at(now):
            return  # rejected or forever: silence
        if known is not None and known.status == "approved":
            if known.consent_at is None:
                if not self._throttled(uid):
                    await self._tell(uid, CONSENT, markup=kb([("Согласен", "acc:yes")]))
            elif not self._throttled(uid):  # agreed, but his context did not start
                await self._tell(uid, BROKEN)
            return
        if known is not None and known.status == "pending":
            if not self._throttled(uid):
                await self._tell(uid, ALREADY)
            return
        if command != "/start":
            if not self._throttled(uid):
                await self._tell(uid, ASK_START)
            return
        if not self._room_for_request():
            await self._dropped(now)
            if not self._throttled(uid):
                await self._tell(uid, CLOSED)
            return
        self.users[uid] = await self.repo.request(uid, getattr(user, "full_name", "") or "",
                                                  getattr(user, "username", None), now)
        self._told[uid] = time.monotonic()
        log.info("access request from %s", log_tag(uid))
        await self._tell(uid, REQUEST_SENT)
        await self._card(self.users[uid])

    async def outsider_button(self, uid: int, data: str | None, msg_id: int | None) -> None:
        """His own button before he is active: «Согласен» starts his planner."""
        async with self._lock(uid):
            await self._consent(uid, data, msg_id)

    async def _consent(self, uid: int, data: str | None, msg_id: int | None) -> None:
        user = self.users.get(uid)
        if data in ("acc:fg", "acc:fgno") and user is not None and user.revoked_at is not None:
            await self._revoked_forget(uid, data == "acc:fg", msg_id)
            return
        if data != "acc:yes" or user is None or user.status != "approved" or user.consent_at is not None:
            return
        self.users[uid] = await self.repo.consent(uid, self.now())
        log.info("%s agreed", log_tag(uid))
        if msg_id is not None:
            try:
                await self.main.tg.edit(msg_id, await self._named(AGREED), chat_id=uid)
            except Exception:  # noqa: BLE001 - the old message is a bonus
                log.debug("consent message not edited")
        ctx = await self._start_or_report(uid)
        if ctx is None:
            await self._tell(uid, BROKEN)
            return
        await self._welcome(ctx)

    def _room_for_request(self) -> bool:
        users = self.users.values()
        if sum(1 for u in users if u.status == "pending") >= OPEN_MAX:
            return False
        clock = self.main.clock
        today = clock.today()
        return sum(1 for u in users if datetime.fromisoformat(u.requested_at).astimezone(clock.tz).date() == today) \
            < DAILY_MAX

    async def _dropped(self, now: datetime) -> None:
        day = now.date().isoformat()
        raw = await self.main.kv.get(DROPPED)
        n = int(raw.get("n", 0)) if isinstance(raw, dict) and raw.get("day") == day else 0
        await self.main.kv.set(DROPPED, {"day": day, "n": n + 1})

    async def _card(self, user: User, *, note: str = "") -> None:
        in_group = None
        if self.member is not None:
            try:
                in_group = await self.member(user.user_id)
            except Exception:  # noqa: BLE001 - the line is a hint, the card goes anyway
                log.warning("getChatMember failed for %s", log_tag(user.user_id))
        group = {True: "да", False: "нет", None: "не проверить"}[in_group]
        text = (f"🙋 Заявка в планер: {who(user)}\nid <code>{user.user_id}</code> · в беседе группы: {group}"
                + (f"\n<i>{escape(note)}</i>" if note else ""))
        let_in = ("Пустить", f"acc:ok:{user.user_id}") if await self.places_left() > 0 \
            else ("мест нет", f"acc:full:{user.user_id}")
        markup = kb([let_in, ("Отклонить", f"acc:no:{user.user_id}")], [("🚫 Навсегда", f"acc:ban:{user.user_id}")])
        try:
            msg = await self.main.tg.send(text, chat_id=self.main.owner.dm_chat, kb=markup)
        except Exception:  # noqa: BLE001 - he never pressed Start in his own DM: the «бот» topic
            log.warning("request card: the owner's DM failed, using the bot topic")
            msg = await self.main.tg.send(text, thread_id=await self.main.bot_thread(), kb=markup)
        await self.repo.set_card(user.user_id, msg)


    async def decide(self, uid: int, action: str) -> tuple[str | None, str]:
        """«Пустить» / «Отклонить» / «🚫 Навсегда» under a request: (a line for the card or None, the answer)."""
        async with self._lock(uid):
            return await self._decide(uid, action)

    async def _decide(self, uid: int, action: str) -> tuple[str | None, str]:
        if not self.loaded:
            return None, NOT_LOADED
        user = self.users.get(uid)
        if user is None or user.status != "pending":
            return None, "заявки уже нет"
        now = self.now()
        stamp = f"{now:%d.%m %H:%M}"
        if action == "ok":
            async with self._places:
                if await self.places_left() <= 0:
                    return None, NO_PLACE
                self.users[uid] = await self.repo.decide(uid, "approved", self.owner_id, now)
            log.info("access granted to %s", log_tag(uid))
            await self._tell(uid, CONSENT, markup=kb([("Согласен", "acc:yes")]))
            return f"✅ пустил {stamp}", "пустил"
        if action == "no":
            self.users[uid] = await self.repo.decide(uid, "blocked", self.owner_id, now,
                                                     until=now + timedelta(days=REJECT_DAYS))
            await self._tell(uid, REJECTED)
            return f"❌ отклонено {stamp}", "отклонил"
        if action == "ban":
            self.users[uid] = await self.repo.decide(uid, "blocked", self.owner_id, now)
            return f"🚫 навсегда {stamp}", "больше не услышишь"
        return None, NO_PLACE if action == "full" else ""

    async def revoke(self, uid: int, *, wipe: bool) -> str:
        async with self._lock(uid):  # a double tap, or his «Согласен» at the same moment
            return await self._revoke(uid, wipe=wipe)

    async def _revoke(self, uid: int, *, wipe: bool) -> str:
        user = self.users.get(uid)
        if user is None or user.status != "approved":
            return "его уже нет в планере"
        if user.consent_at is None:  # let in but never agreed: no data, nothing to keep for 30 days
            self.users[uid] = await self.repo.decide(uid, "blocked", self.owner_id, self.now())
            return "отозвал: он ещё не начинал"
        await self.tenants.remove(uid)
        self.users[uid] = await self.repo.revoke(uid, self.owner_id, self.now())
        log.info("access revoked for %s (wipe=%s)", log_tag(uid), wipe)
        if wipe:
            if not await self._wipe(uid):
                await self._tell(uid, REVOKED)
                return f"отозвал, но папку стереть не вышло: удалится через {KEEP_DAYS} дней"
            self.users[uid] = await self.repo.purged(uid)
            await self._tell(uid, WIPED)
            return "отозвал и стёр"
        await self._tell(uid, REVOKED)
        await self._send_export(uid)
        return f"отозвал: данные удалятся через {KEEP_DAYS} дней"

    async def unblock(self, uid: int) -> str:
        async with self._lock(uid):
            return await self._unblock(uid)

    async def _unblock(self, uid: int) -> str:
        if not self.loaded:
            return NOT_LOADED
        user = self.users.get(uid)
        if user is None or user.status != "blocked":
            return "он не заблокирован"
        if user.revoked_at is not None and user.consent_at is not None and self._folder(uid).exists():
            async with self._places:
                if await self.places_left() <= 0:
                    return NO_PLACE
                self.users[uid] = await self.repo.restore(uid)
            if await self._start_or_report(uid) is not None:
                await self._tell(uid, RESTORED)
            return "вернул"
        await self.repo.delete(uid)  # never let in, or nothing left: he may ask again
        self.users.pop(uid, None)
        return "разблокировал: может снова подать заявку"

    async def users_view(self) -> tuple[str, InlineKeyboardMarkup | None]:
        """/users: who is in, who is waiting, whose data is still kept, each with buttons; the other blocked people as
        a count with a button to their pages (blocked_view), so the list stays one message."""
        head = [] if self.loaded else [NOT_LOADED]
        if not self.users:
            return "\n".join([*head, "Кроме тебя в планере никого. Заявки приходят сюда карточками."]), None
        today = self.main.clock.today()
        month = today.replace(day=1)
        lines = [f"{USERS_HEAD}: {await self.places_left()} из {await self.main.kv.get('max_users')} (с тобой)", *head]
        rows: list[list[tuple[str, str]]] = []
        room = await self.places_left() > 0
        blocked = 0
        for user in list(self.users.values()):  # a stranger's /start may add a row while one line awaits
            since = _iso(user.consent_at or user.decided_at or user.requested_at)
            day = f"с {since:%d.%m}" if since else ""
            label = user.name[:12] or str(user.user_id)
            if user.status == "approved":
                tokens = ""
                ctx = self.tenants.get(user.user_id)
                if ctx is not None:
                    used = sum(p + c for p, c in (await ctx.usage.tokens_between(month, today)).values())
                    tokens = f", {used // 1000}k токенов за месяц"
                state = "в планере" if user.consent_at else "ещё не согласился"
                lines.append(f"• {who(user)} — {state} {day}{tokens}")
                rows.append([(f"Отозвать {label}", f"acc:rv:{user.user_id}"),
                             ("…и стереть", f"acc:wp:{user.user_id}")])
            elif user.status == "pending":
                lines.append(f"• {who(user)} — ждёт решения {day}")
                let_in = (f"Пустить {label}", f"acc:ok:{user.user_id}") if room \
                    else (f"мест нет ({label})", f"acc:full:{user.user_id}")
                rows.append([let_in, ("Отклонить", f"acc:no:{user.user_id}"),
                             ("🚫", f"acc:ban:{user.user_id}")])
            elif user.revoked_at:  # his folder waits 30 days: «Разблокировать» brings him back
                lines.append(f"• {who(user)} — отозван, данные ещё на месте")
                rows.append([(f"Разблокировать {label}", f"acc:ub:{user.user_id}")])
            else:
                blocked += 1
        if blocked:
            lines.append(f"🚫 заблокированы: {blocked}")
            rows.append([(f"Заблокированные ({blocked})", "acc:bl:0")])
        return "\n".join(lines), kb(*rows) if rows else None

    def _blocked(self) -> list[User]:
        """The blocked people without data kept (rejected for now or for good), the latest decision first."""
        found = [u for u in self.users.values() if u.status == "blocked" and not u.revoked_at]
        return sorted(found, key=lambda u: u.decided_at or u.requested_at, reverse=True)

    async def blocked_view(self, page: int) -> tuple[str, InlineKeyboardMarkup]:
        """One page of the blocked people with «Разблокировать» each (acc:bl:<page>); «← /users» goes back."""
        people = self._blocked()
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


    def claim_forget(self, uid: int) -> bool:
        """«Да, удалить всё» pressed: False when his deletion already runs (a double tap answers at once)."""
        if uid in self._forgetting:
            return False
        self._forgetting.add(uid)
        return True

    def release_forget(self, uid: int) -> None:
        self._forgetting.discard(uid)

    async def forget(self, uid: int) -> None:
        """/forget confirmed: his context, folder and row go now; he may ask again."""
        async with self._lock(uid):
            await self._forget(uid)

    async def _forget(self, uid: int) -> None:
        await self.tenants.remove(uid)
        if not await self._wipe(uid):
            if uid in self.users:  # out now; the daily job retries the folder tomorrow (revoked KEEP_DAYS ago),
                # decided by himself: once the folder is gone the row goes too, /start works again
                self.users[uid] = await self.repo.revoke(uid, uid, self.now() - timedelta(days=KEEP_DAYS))
            await self._tell(uid, NOT_WIPED)
            return
        await self.repo.delete(uid)
        self.users.pop(uid, None)
        log.info("%s forgot himself", log_tag(uid))
        await self._tell(uid, FORGOTTEN)

    async def _revoked_exit(self, uid: int, command: str) -> None:
        """A revoked person's /export (his folder while it is kept) and /forget (asked once more with buttons)."""
        if command == "/export":
            if self._folder(uid).exists():
                await self._send_export(uid)
            return
        await self._tell(uid, FORGET_ASK, markup=kb([("Да, удалить всё", "acc:fg"), ("Нет", "acc:fgno")]))

    async def _revoked_forget(self, uid: int, yes: bool, msg_id: int | None) -> None:
        """His «Да, удалить всё» after the revocation: the folder goes now; the row (the owner's decision) stays."""
        if msg_id is not None:
            try:
                await self.main.tg.edit(msg_id, "удаляю…" if yes else "ничего не удаляю", chat_id=uid)
            except Exception:  # noqa: BLE001 - the old message is a bonus
                log.debug("forget question not edited")
        if not yes:
            return
        if not await self._wipe(uid):  # still revoked: the daily job retries
            await self._tell(uid, NOT_WIPED)
            return
        self.users[uid] = await self.repo.purged(uid)
        log.info("revoked %s forgot himself", log_tag(uid))
        await self._tell(uid, FORGOTTEN_REVOKED)

    async def export(self, uid: int) -> bytes:
        return await asyncio.to_thread(export_bytes, self._folder(uid))  # a copy and a zip: off the event loop

    async def _send_export(self, uid: int) -> None:
        try:
            data = await self.export(uid)
            await self.main.tg.send_document(data, "planner-export.zip", caption="твои данные", chat_id=uid)
        except Exception as exc:  # noqa: BLE001 - the archive is a courtesy; the data stays 30 days
            log.warning("export to %s failed (%s)", log_tag(uid), type(exc).__name__)


    async def seen(self, uid: int) -> None:
        """An update from an active person: last_seen once a day (the inactivity cleanup)."""
        today = self.main.clock.today()
        if self._seen.get(uid) == today:
            return
        self._seen[uid] = today
        before = self.users.get(uid)
        await self.repo.seen(uid, self.now())
        user = await self.repo.get(uid)
        # no lock (his every update): a revoke or a decision during the awaits wrote its own row, keep that one
        if user is not None and self.users.get(uid) is before:
            self.users[uid] = user

    async def daily(self) -> None:
        now = self.now()
        for uid in list(self.users):
            async with self._lock(uid):  # «Разблокировать» or his /forget in the same second: his row as it is now
                await self._daily_one(uid, now)
        raw = await self.main.kv.get(DROPPED)
        if isinstance(raw, dict) and raw.get("day") != now.date().isoformat() and int(raw.get("n", 0)):
            await self._owner_line(f"отброшено заявок {raw['day']}: {raw['n']} (лимит {OPEN_MAX} открытых "
                                   f"и {DAILY_MAX} в день)")
            await self.main.kv.set(DROPPED, None)

    async def _daily_one(self, uid: int, now: datetime) -> None:
        user = self.users.get(uid)
        if user is None:
            return
        until = _iso(user.blocked_until)
        if user.status == "blocked" and not user.revoked_at and until is not None and until <= now:
            await self.repo.delete(uid)  # a rejection that ran out: he may ask again anyway, /users stays short
            self.users.pop(uid, None)
            return
        revoked = _iso(user.revoked_at)
        if revoked is not None:
            if now - revoked >= timedelta(days=KEEP_DAYS) and await self._wipe(uid):  # failed: again tomorrow
                if user.decided_by == uid:  # his own /forget whose wipe failed: not a ban, the row goes
                    await self.repo.delete(uid)
                    self.users.pop(uid, None)
                    log.info("%s forgot himself (retried)", log_tag(uid))
                    return
                self.users[uid] = await self.repo.purged(uid)  # the owner's ban stays a ban
                log.info("revoked %s: folder removed", log_tag(uid))
            return
        seen = _iso(user.last_seen)
        if not user.active or seen is None:
            return
        warned = _iso(user.warned_at)
        if warned is None and now - seen >= timedelta(days=INACTIVE_DAYS - WARN_BEFORE):
            await self._tell(uid, INACTIVE_WARNING)
            await self.repo.warned(uid, now)
            await self._refresh(uid)
        elif warned is not None and now - seen >= timedelta(days=INACTIVE_DAYS) \
                and now - warned >= timedelta(days=WARN_BEFORE):
            await self.tenants.remove(uid)
            if await self._wipe(uid):  # failed: his row stays, tried again tomorrow
                await self.repo.delete(uid)
                self.users.pop(uid, None)
                await self._tell(uid, INACTIVE_GONE)
                await self._owner_line(f"{escape(user.name) or uid}: 90 дней тишины, данные удалены")


    def _folder(self, uid: int) -> Path:
        return user_dir(self.main.settings.data_dir, uid)

    async def _wipe(self, uid: int) -> bool:
        """His folder removed; False (a log line and one to the owner) when it could not be."""
        if uid == self.owner_id:  # never the owner's: his data is only ever moved, by hand
            raise ValueError("refusing to delete the owner's folder")
        folder = self._folder(uid)
        if folder.parent.name != USERS or folder.name != str(uid):
            raise ValueError(f"unexpected folder {folder}")
        if not folder.exists():
            return True
        try:
            await asyncio.to_thread(shutil.rmtree, folder)
        except OSError as exc:
            log.error("could not remove the folder of %s (%s)", log_tag(uid), type(exc).__name__)
            await self._owner_line(f"не смог стереть папку {log_tag(uid)}: {type(exc).__name__}, проверь на сервере")
            return False
        return True

    async def _start_or_report(self, uid: int) -> AppContext | None:
        """His context, jobs and registry entry; a failure is one line to the owner (he stays approved)."""
        from planner.packs import guest_jobs

        found = self.tenants.get(uid)
        if found is not None:
            return found
        ctx = None
        try:
            ctx = await self.open_tenant(uid)
            ctx.access = self
            self.tenants.add(ctx)
            await self.tenants.schedule(ctx, guest_jobs(ctx.features))
            return ctx
        except Exception:
            log.exception("could not start %s", log_tag(uid))
            if ctx is not None:
                if self.tenants.get(uid) is ctx:
                    await self.tenants.remove(uid)
                else:
                    await ctx.db.close()
            await self._owner_line(f"⚠️ планер {uid} не запустился — подробности в логах")
            return None

    async def _welcome(self, ctx: AppContext) -> None:
        uid = ctx.owner.id
        if uid is None:
            return
        await self._tell(uid, WELCOME)
        for step in ctx.onboarding:
            try:
                await step(ctx)
            except Exception:
                log.exception("an onboarding step failed for %s", log_tag(uid))
        morning = next((j for f in ctx.features for j in f.jobs() if j.id == "proactive.morning"), None)
        if morning is not None:
            try:
                await morning.func(ctx)
            except Exception:
                log.exception("the first morning failed for %s", log_tag(uid))
