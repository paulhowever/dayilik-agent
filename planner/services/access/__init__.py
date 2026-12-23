"""Access to the planner for anyone but the owner.

A stranger's /start in the private chat is a request: a card in the owner's private chat with «Пустить»,
«Отклонить», «🚫 Навсегда». Let in, he gets the consent with «Согласен»; after it his context starts
(planner/tenants.py) and the welcome comes: after «Согласен» in the Mini App with «Настроить утро» until its «Твоё утро»
is done (setup.py), after «Согласен» in the chat at once with the defaults; the chat asks nothing.
Rejected: blocked for 30 days; forever: silence. /users is the owner's list (revoke, revoke and wipe, unblock);
/forget and /export are the person's. A revoked person's folder goes 30 days later, an inactive one's after 90
days and a warning.

Statuses live in memory (loaded at start, changed with every decision): the middleware reads no base per update.
Only the owner's id ever decides; the owner is never a row.

The package: this module holds the texts and `Access`, the facade (its state, the locks, the shared helpers); the
work is in requests (a stranger's request and consent), decisions (the owner's buttons, starting a context, the
wipe), wizard (the questions after «Согласен»), views (/users and the blocked pages) and lifetime (/forget, /export,
last_seen, the daily job). Their functions take the facade and call each other through it, so a test may replace any
method on one instance.
"""

from __future__ import annotations

import asyncio
import logging
import shutil  # noqa: F401 - tests patch acc.shutil.rmtree (the wipe in decisions)
import time
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.db import Database
from planner.repo.users import User, UsersRepo
from planner.services import ceilings
from planner.services.access import model_terms
from planner.services.notify import ping_owner
from planner.storage import log_tag, user_dir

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
USERS_HEAD = "Свободных мест"  # the first words of /users: the buttons under it redraw the list, not a card
BLOCKED_HEAD = "Заблокированы"  # the first words of the blocked list (acc:bl:<page>)
BLOCKED_PAGE = 20  # rows of the blocked list per message: /users itself shows them as a count
OLD_GUESTS = "state:allowed_users_moved"  # ALLOWED_USERS turned into requests once, not after every /forget

# the bot's profile, set at start (app.py, tg.set_profile): seen before
# /start, so one text for everyone and no name in it
PROFILE = "Кидай сюда дела как в „Избранное“ — разложу по дням и напомню вовремя.\nВход по заявке."
PROFILE_SHORT = ""  # no «Описание» line on the profile page at all

# {owner}: the owner_name setting, one form of it (blank: «владелец»), so every text names him in the nominative
REQUEST_SENT = (  # a stranger's /start: what this is, and that the request went — one message
    "Это планер в Telegram: пишешь дела, сроки и кидаешь фото своими словами — он раскладывает по дням и "
    "напоминает.\n\n"
    "Вход по заявке. Я её отправил: пустит {owner} — напишу сюда."
)
ALREADY = "Заявка уже ушла. Напишу, когда {owner} пустит."  # his repeat, once a THROTTLE; then silence
CLOSED = "сейчас заявки не принимаются"
ASK_START = "напиши /start, чтобы попросить доступ"
REJECTED = "{owner} пока не пустил"
NO_PLACE = "мест нет: сначала кого-то отозвать в /users"
BROKEN = "у тебя бот пока не запустился, {owner} уже знает"
STARTING = "секунду, бот только что перезапустился и ещё поднимается: напиши ещё раз через минуту"
NOT_LOADED = "таблица доступа не загрузилась: перезапусти бота"
FORGETTING = "уже удаляю"
FORGET_ASK = ("Удалить всё твоё — план, заметки, историю — сразу и без возврата? Копии на сервере и вне его через "
              "14 дней станут нечитаемыми; имя, @ник и id останутся в копиях общей базы до "
              "шести месяцев. Архив перед этим — /export.")
# The terms about data, the short text and the full one under «Подробнее». Each claim is true in
# code: one base per person (storage.py); a look goes through deploy/peek.sh into his access_log, he is told the reason
# (services/access_log); the model by the provider in use (model_terms); a receipt keeps the message for 90 days, edit
# lines 30, the dialog a day (housekeeping); copies sealed with his own key, keys gone in 14 days; /bug sends what he
# picked. tests/test_access.py ties the numbers to the scripts and the code.
# The terms in parts: the chat glues them into CONSENT, the app's /api/status sends the parts (one text, no copy)
CONSENT_INTRO = "Это планер: кидаешь дела, фото и дедлайны своими словами — бот раскладывает и напоминает."
CONSENT_HEAD = "Коротко о данных"
CONSENT_POINTS = (
    "• Твои дела живут в отдельной базе, только твоей.",
    "• {owner} в неё не заходит — а если откроет для починки, ты увидишь это сам, с причиной.",
    "• {model}",
    "• {owner} видит твоё имя и только числа — сколько записей, вопросов, ошибок, — но не тексты. Общие числа по трём "
    "и больше людям, без имён, остаются и после /forget.",
    "• В день — до {messages} сообщений и {files} фото или файлов, PDF — до 5 МБ.",
    "• Удалить всё — /forget (копии станут нечитаемыми за 14 дней; имя, @ник и id в копиях общей "
    "базы — до шести месяцев), забрать копию — /export.",
)
CONSENT_TAIL = "Согласен — жми кнопку, без неё бот молчит."
CONSENT = (
    f"{CONSENT_INTRO}\n"
    f"{{owner}} пустил тебя. {CONSENT_HEAD}:\n"
    + "\n".join(CONSENT_POINTS)
    + f"\n\n{CONSENT_TAIL}"
)
# {messages}, {files}: the guest's ceilings a day, the owner's settings (services/ceilings), filled with {owner}.
# «Счётчики» is people_stats (numbers only, the day's sums over three people or more, kept after /forget as no one's
# data); 5 МБ is media/files.IMAGE_LIMIT, the test ties them
CONSENT_FULL = (  # «Подробнее»: each point led by a bold word
    "Это планер: кидаешь дела, фото и дедлайны своими словами — бот раскладывает и напоминает.\n"
    "{owner} пустил тебя. Подробно о данных:\n"
    "• <b>Сервер.</b> Бот работает на его сервере, и технически он может прочитать твой план; гарантия, что не "
    "читает, — его слово. Текст твоего сообщения бот хранит в квитанции 90 дней. Ещё "
    "остаются пункты плана и напоминания, то, что ты просил запомнить, строки для правок 30 дней и разговор за "
    "сутки. Если он откроет твою базу для "
    "починки, ты получишь строку с причиной; список — в /memory. Это обещание: обойти его технически можно.\n"
    "• <b>Модель.</b> {model_full} Мини-приложение может идти через Cloudflare.\n"
    "• <b>Счётчики.</b> {owner} видит твоё имя, @ник и только числа: сколько дней ты пользуешься ботом и в скольких "
    "открывал приложение, на какой день записал первое дело, сколько записей и из них со сроком, сколько "
    "утренних планов бот прислал, сколько вопросов, токенов и ошибок, — но не тексты. Общие числа за день по "
    "трём и больше людям, без имён, остаются и после /forget: это уже не твои данные.\n"
    "• <b>Фото и файлы.</b> В день — до {files} фото или файлов (чат и приложение вместе) и до {messages} "
    "сообщений в чате; PDF — до 5 МБ.\n"
    "• <b>Удаление.</b> /forget удаляет всё твоё сразу; копии на сервере и вне его через 14 дней становятся "
    "нечитаемыми. Имя, @ник и id лежат и в общей базе: её копии вне сервера живут до шести месяцев. "
    "Жалоба (/bug) уходит владельцу с тем, что ты сам выберешь, и остаётся у него.\n\n"
    "Согласен — жми кнопку, без неё бот молчит."
)
# a guest who agreed before the terms' last change (TERMS): this line once, after the deploy, no new «Согласен»
TERMS = 3  # 2: «Счётчики» and the caps; 3: the days the app was opened
TERMS_SEEN = "state:terms"  # his base: the terms he has read, set at «Согласен» and when the line is out
TERMS_NEWS = ("Новое в условиях: {owner} видит твоё имя и только числа — сколько записей, вопросов, ошибок, — но не "
              "тексты; общие числа по трём и больше людям, без имён, остаются и после /forget. В день — до "
              "{messages} сообщений и {files} фото или файлов, PDF — до 5 МБ.")
TERMS_NEWS_APP = ("Новое в условиях: {owner} видит ещё несколько чисел — в скольких днях ты открывал приложение "
                  "daylik, на какой день записал первое дело, сколько записей со сроком и сколько утренних планов "
                  "бот прислал. Тексты он по-прежнему не видит.")
NEWS_OF = {2: TERMS_NEWS, 3: TERMS_NEWS_APP}  # each change's line, said in order to who read the terms before it
MORE = "acc:more"  # «Подробнее» under the consent: the same message becomes CONSENT_FULL
# what «Пустить» sends instead of the wall of terms; the terms wait in the app, or here
LET_IN = "{owner} пустил тебя.\nОткрой daylik: условия и настройка утра, это минута."
LET_IN_NO_APP = ("{owner} пустил тебя.\nУсловия и настройка утра — в приложении: кнопка daylik слева от поля "
                 "ввода.")
HERE = "acc:chat"  # «Здесь, в чате» under it: the same message becomes CONSENT
HERE_TEXT = "Здесь, в чате"
LETIN = "state:letin_msgs"  # {uid: msg_id} of the «пустили» messages that still carry the invitation, not the terms


def consent_kb(*, more: bool = True) -> InlineKeyboardMarkup:
    return kb([("Согласен", "acc:yes"), *([("Подробнее", MORE)] if more else [])])


AGREED = CONSENT.rsplit("\n\n", 1)[0] + "\n\n✅ согласен"
START = (  # his /start later; after «Согласен» — WELCOME
    "Пиши сюда как в «Избранное», своими словами — я разложу в план и верну вовремя.\n\n"
    "Например:\n"
    "• «сдать отчёт до пятницы» — запишу со сроком и напомню\n"
    "• «напомни в 18:00 позвонить маме» — напоминание\n"
    "• фото расписания — поставлю пары в неделю\n\n"
    "Каждое утро пришлю план дня. Не то понял — жми «Не то» под квитанцией.\n"
    "Настройки — кнопка daylik внизу, карта команд — /help."
)
WELCOME = f"Готово, это твой планер. {START}"
REVOKED = "{owner} закрыл доступ. Твои данные удалятся через 30 дней, архив — ниже."
WIPED = "{owner} закрыл доступ, твои данные удалены."
RESTORED = "{owner} снова открыл доступ: всё на месте."
FORGOTTEN = "Всё удалил. Захочешь вернуться — /start."
FORGOTTEN_REVOKED = "Всё удалил."
NOT_WIPED = "Удалить файлы сразу не вышло, {owner} уже знает и удалит их сам."
EXPORT_FAILED = (f"Архив сейчас прислать не вышло: попробуй /export позже. Данные хранятся {KEEP_DAYS} дней "
                 "с закрытия доступа.")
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


# the work, after the texts and helpers above that it imports from here
from planner.services.access import decisions, entry, lifetime, requests, setup, views, wizard  # noqa: E402
from planner.services.access.lifetime import export_bytes  # noqa: E402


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
        self.monotonic: Callable[[], float] = time.monotonic  # the throttle's clock: a test sets its own
        self._seen: dict[int, date] = {}
        self._locks: dict[int, asyncio.Lock] = {}  # one decision per person at a time (a double tap)
        self._places = asyncio.Lock()  # the places are a shared count: check and take them in one go
        self._forgetting: set[int] = set()  # a second «Да, удалить всё» answers at once instead of queueing
        self.loaded = False  # load() failed: nobody is let in or decided on (an empty table is no ban list)
        self.starting: set[int] = set()  # active people whose contexts start_people() has not opened yet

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
        """The rows and every active person's context, in one go (the tests; app.py runs the two apart)."""
        await self.load_rows()
        await self.start_people()

    async def load_rows(self) -> None:
        """At start, after the owner's scheduler: the rows, ALLOWED_USERS turned into requests; the active people
        are marked `starting` until start_people() opens their contexts."""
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
        self.starting = {u.user_id for u in self.users.values() if u.active and u.revoked_at is None}

    async def start_people(self) -> None:
        """Every active person's context, one by one: in the background at start, while the owner's polling already
        runs. Each under his decision lock: a revoke or an unblock pressed meanwhile
        goes before or after his start, never in the middle."""
        for uid in sorted(self.starting):
            try:
                async with self._lock(uid):
                    user = self.users.get(uid)
                    if user is None or not user.active or user.revoked_at is not None or self.tenants.get(uid):
                        continue  # decided on meanwhile
                    ctx = await self._start_or_report(uid)
                    if ctx is not None:
                        await self._resume(ctx)
            finally:
                self.starting.discard(uid)

    async def in_group(self, uid: int) -> bool | None:
        """Is he in the groupmates' chat (getChatMember): None when it cannot be checked (no chat, an error)."""
        if self.member is None:
            return None
        try:
            return await self.member(uid)
        except Exception:  # noqa: BLE001 - a hint, never worth a failure
            log.warning("getChatMember failed for %s", log_tag(uid))
            return None

    async def places_left(self) -> int:
        taken = 1 + sum(1 for u in self.users.values() if u.status == "approved")
        return int(await self.main.kv.get("max_users") or 0) - taken

    async def _tell(self, uid: int, text: str, *, markup: InlineKeyboardMarkup | None = None) -> int | None:
        """A message to his private chat; he may have blocked the bot: then a log line, nothing else."""
        try:
            return await self.main.tg.send(await self._named(text), chat_id=uid, kb=markup)
        except Exception as exc:  # noqa: BLE001 - e.g. Forbidden: he blocked the bot
            log.warning("could not write to %s (%s)", log_tag(uid), type(exc).__name__)
            return None

    async def _named(self, text: str) -> str:
        for what in ceilings.SETTING:  # the caps as the owner set them now, never a number written in the text
            if f"{{{what}}}" in text:
                text = text.replace(f"{{{what}}}", str(await ceilings.of(self.main, what)))
        if "{model" in text:
            text = model_terms.fill(text, model_terms.readers(self.main.llm))
        return named(text, str(await self.main.kv.get("owner_name") or ""))

    async def named_text(self, text: str) -> str:
        """A text for a person with the owner's name in it ({owner}): only the name leaves the owner's settings."""
        return await self._named(text)

    async def to_owner(self, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
        """A line about a person for the owner, with its buttons: his private chat, the «бот» topic if Telegram
        refuses it (notify.ping_owner); a failure is a log line, never the person's."""
        try:
            await ping_owner(self.main, text, who="access", kb=markup)
        except Exception:  # noqa: BLE001 - a bonus line
            log.warning("could not send a line about a person to the owner")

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

    def _folder(self, uid: int) -> Path:
        return user_dir(self.main.settings.data_dir, uid)

    # --- strangers (bot/middleware.py routes every private update of a non-active person here): requests.py ---

    async def outsider(self, user: Any, text: str | None) -> None:
        """A private message from someone who is not the owner and not an active person."""
        if getattr(user, "is_bot", False):
            return
        if user.id in self.starting:  # his context is opening (start_people holds his lock): no wait, one line
            if not self._throttled(user.id):
                await self._tell(user.id, STARTING)
            return
        async with self._lock(user.id):  # two quick /start are one request, not two cards
            await self._outsider(user, text)

    async def _outsider(self, user: Any, text: str | None) -> None:
        await requests.outsider(self, user, text)

    async def outsider_button(self, uid: int, data: str | None, msg_id: int | None) -> None:
        """His own button before he is active: «Согласен» starts his planner."""
        async with self._lock(uid):
            await self._consent(uid, data, msg_id)

    async def invite_open(self, uid: int) -> int | None:
        return await entry.invite_open(self, uid)

    async def setup_line(self, uid: int) -> int | None:
        """The id of his welcome while it carries «Настроить утро», else None."""
        ctx = self.tenants.get(uid)
        return await setup.line(ctx) if ctx is not None else None

    async def _consent(self, uid: int, data: str | None, msg_id: int | None) -> None:
        await requests.consent(self, uid, data, msg_id)

    def _throttled(self, uid: int) -> bool:
        return requests.throttled(self, uid)

    def _room_for_request(self) -> bool:
        return requests.room_for_request(self)

    async def _dropped(self, now: datetime) -> None:
        await requests.dropped(self, now)

    async def _card(self, user: User, *, note: str = "") -> None:
        await requests.card(self, user, note=note)

    # --- the owner's buttons: decisions.py ---

    async def decide(self, uid: int, action: str) -> tuple[str | None, str]:
        """«Пустить» / «Отклонить» / «🚫 Навсегда» under a request: (a line for the card or None, the answer)."""
        async with self._lock(uid):
            return await self._decide(uid, action)

    async def _decide(self, uid: int, action: str) -> tuple[str | None, str]:
        return await decisions.decide(self, uid, action)

    async def revoke(self, uid: int, *, wipe: bool) -> str:
        async with self._lock(uid):  # a double tap, or his «Согласен» at the same moment
            return await self._revoke(uid, wipe=wipe)

    async def _revoke(self, uid: int, *, wipe: bool) -> str:
        return await decisions.revoke(self, uid, wipe=wipe)

    async def unblock(self, uid: int) -> str:
        async with self._lock(uid):
            return await self._unblock(uid)

    async def _unblock(self, uid: int) -> str:
        return await decisions.unblock(self, uid)

    async def _wipe(self, uid: int) -> bool:
        """His folder removed; False (a log line and one to the owner) when it could not be."""
        return await decisions.wipe(self, uid)

    async def _start_or_report(self, uid: int) -> AppContext | None:
        """His context, jobs and registry entry; a failure is one line to the owner (he stays approved)."""
        return await decisions.start_or_report(self, uid)

    async def _welcome(self, ctx: AppContext, *, app: bool) -> None:
        """Right after «Согласен» (in the app or in the chat): the welcome, the setup's or the summary's (go_on)."""
        await decisions.welcome(self, ctx, app=app)

    async def wizard_press(self, ctx: AppContext, key: str, choice: str) -> wizard.Reply | None:
        """His answer to a question after «Согласен» stored (None: not the step he is on); then, either way, go_on."""
        return await wizard.answer(ctx, key, choice)

    async def ask_again(self, ctx: AppContext) -> None:
        """His /start: a welcome that was lost comes now; one on his screen is not sent again."""
        await decisions.go_on(self, ctx)

    async def start_copy(self, ctx: AppContext, msg_id: int) -> None:
        """His /start answered again: one live copy, the one before goes."""
        await entry.replace(self, ctx, "start", msg_id)

    async def go_on(self, ctx: AppContext) -> None:
        """The welcome he still waits for: the setup's, or after it the summary's and his first morning."""
        await decisions.go_on(self, ctx)

    async def _resume(self, ctx: AppContext) -> None:
        """His context opened again (at start, «Разблокировать»): the features' resume steps (ctx.resume)."""
        await decisions.resume(self, ctx)

    # --- the owner's lists: views.py ---

    async def users_view(self) -> tuple[str, InlineKeyboardMarkup | None]:
        """/users: who is in, who is waiting, whose data is still kept, each with buttons; the other blocked people as
        a count with a button to their pages (blocked_view), so the list stays one message."""
        return await views.users_view(self)

    def _blocked(self) -> list[User]:
        """The blocked people without data kept (rejected for now or for good), the latest decision first."""
        return views.blocked(self)

    async def blocked_view(self, page: int) -> tuple[str, InlineKeyboardMarkup]:
        """One page of the blocked people with «Разблокировать» each (acc:bl:<page>); «← /users» goes back."""
        return await views.blocked_view(self, page)

    # --- the person's own exit and every day: lifetime.py ---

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
        await lifetime.forget(self, uid)

    async def _revoked_exit(self, uid: int, command: str) -> None:
        """A revoked person's /export (his folder while it is kept) and /forget (asked once more with buttons)."""
        await lifetime.revoked_exit(self, uid, command)

    async def _revoked_forget(self, uid: int, yes: bool, msg_id: int | None) -> None:
        """His «Да, удалить всё» after the revocation: the folder goes now; the row (the owner's decision) stays."""
        await lifetime.revoked_forget(self, uid, yes, msg_id)

    async def export(self, uid: int) -> bytes:
        # a copy and a zip: off the event loop
        return await asyncio.to_thread(export_bytes, self._folder(uid), self.main.clock.tz)

    async def _send_export(self, uid: int) -> None:
        await lifetime.send_export(self, uid)

    async def seen(self, uid: int) -> None:
        """An update from an active person: last_seen once a day (the inactivity cleanup)."""
        await lifetime.seen(self, uid)

    async def daily(self) -> None:
        """Revoked folders past 30 days, the inactivity warning and cleanup, yesterday's turned-away requests; the
        ticket cards the owner's quiet hours held back, if their timer was lost (services/tickets)."""
        await lifetime.daily(self)
        from planner.services import people_stats, tickets

        await tickets.flush(self.main)
        await people_stats.write_day(self, self.main.clock.today() - timedelta(days=1))

    async def _daily_one(self, uid: int, now: datetime) -> None:
        await lifetime.daily_one(self, uid, now)


