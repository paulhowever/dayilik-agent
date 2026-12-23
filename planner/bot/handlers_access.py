"""Access commands and buttons (planner/services/access): the owner's /users, /allow and request cards, a person's
/export and /forget. A stranger's /start and «Согласен» never get here: the access middleware hands them over."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from planner.services.access import BLOCKED_HEAD, FORGET_ASK, FORGETTING, USERS_HEAD, allowlist, kb, setup, wizard

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.access import Access

log = logging.getLogger(__name__)

CARD_ACTIONS = ("ok", "no", "ban", "full")


async def _main(_event: object, ctx: AppContext) -> bool:
    return ctx.runs_instance and ctx.access is not None


async def _person(_event: object, ctx: AppContext) -> bool:
    return not ctx.runs_instance and ctx.access is not None


def _under(message: Message) -> int | None:
    return message.reply_to_message.message_id if message.reply_to_message is not None else None


async def _typed(message: Message, ctx: AppContext) -> bool:
    return await wizard.typed(ctx, message.text or "", _under(message)) is not None


def _target(data: str) -> tuple[str, int] | None:
    parts = data.split(":")
    if len(parts) != 3 or not parts[2].lstrip("-").isdigit():
        return None
    return parts[1], int(parts[2])


# an owner's button: (the callback, the context, the access, the action, the uid — the page for bl/us — the message)
type Button = Callable[[CallbackQuery, AppContext, Access, str, int, Message | None], Awaitable[None]]


async def _relist(access: Access, msg: Message) -> None:
    """The list follows the decision: the blocked people's first page or /users, whichever the button was under."""
    blocked = (msg.text or "").startswith(BLOCKED_HEAD)
    text, markup = await (access.blocked_view(0) if blocked else access.users_view())
    await msg.edit_text(text, reply_markup=markup)


async def _card(cb: CallbackQuery, _ctx: AppContext, access: Access, action: str, uid: int,
                msg: Message | None) -> None:
    """«Пустить» / «Отклонить» / «🚫» under a request card or in /users."""
    line, answer = await access.decide(uid, action)
    if line and msg is not None:
        if (msg.text or "").startswith(USERS_HEAD):  # pressed in /users: the list follows the decision
            await _relist(access, msg)
        else:
            await msg.edit_text(f"{msg.html_text}\n{line}", reply_markup=None)
    await cb.answer(answer)


async def _wipe_ask(cb: CallbackQuery, ctx: AppContext, _access: Access, _action: str, uid: int,
                    _msg: Message | None) -> None:
    await cb.answer()  # an irreversible deletion: one more «Да»
    await ctx.tg.send(f"Стереть данные {uid} сразу, без 30 дней?", chat_id=cb.from_user.id,
                      kb=kb([("Да, стереть", f"acc:wpy:{uid}"), ("Нет", f"acc:wpn:{uid}")]))


async def _wipe_no(cb: CallbackQuery, _ctx: AppContext, _access: Access, _action: str, _uid: int,
                   msg: Message | None) -> None:
    if msg is not None:
        await msg.edit_text("не стираю", reply_markup=None)
    await cb.answer()


async def _wipe_yes(cb: CallbackQuery, _ctx: AppContext, access: Access, _action: str, uid: int,
                    msg: Message | None) -> None:
    answer = await access.revoke(uid, wipe=True)
    if msg is not None:
        await msg.edit_text(answer, reply_markup=None)
    await cb.answer(answer)


async def _page(cb: CallbackQuery, _ctx: AppContext, access: Access, action: str, page: int,
                msg: Message | None) -> None:
    """The blocked people's pages (acc:bl:<page>) and back to /users (acc:us:0)."""
    if msg is not None:
        text, markup = await (access.blocked_view(page) if action == "bl" else access.users_view())
        await msg.edit_text(text, reply_markup=markup)
    await cb.answer()


async def _revoke(cb: CallbackQuery, _ctx: AppContext, access: Access, _action: str, uid: int,
                  msg: Message | None) -> None:
    answer = await access.revoke(uid, wipe=False)
    if msg is not None:
        await _relist(access, msg)
    await cb.answer(answer)


async def _unblock(cb: CallbackQuery, _ctx: AppContext, access: Access, _action: str, uid: int,
                   msg: Message | None) -> None:
    answer = await access.unblock(uid)
    if msg is not None:
        await _relist(access, msg)
    await cb.answer(answer)


OWNER_BUTTONS: dict[str, Button] = {
    **dict.fromkeys(CARD_ACTIONS, _card),
    "wp": _wipe_ask, "wpn": _wipe_no, "wpy": _wipe_yes,
    "bl": _page, "us": _page,
    "rv": _revoke, "ub": _unblock,
}


def build_router() -> Router:
    owner = Router(name="access-owner")
    owner.message.filter(_main)
    owner.callback_query.filter(_main)

    @owner.message(Command("users"))
    async def users(message: Message, ctx: AppContext) -> None:
        assert ctx.access is not None
        text, markup = await ctx.access.users_view()
        await message.reply(text, reply_markup=markup)

    @owner.message(Command("allow", "disallow"))
    async def whitelist(message: Message, command: CommandObject, ctx: AppContext) -> None:
        """The owner's whitelist: /allow lists, /allow @nick or an id adds, /disallow @nick removes."""
        assert ctx.access is not None
        if message.from_user is None or not ctx.owner.is_owner(message.from_user.id):
            return  # it lets people in: only his own word
        arg = command.args or ""
        text = await (allowlist.allow(ctx.access, arg) if command.command == "allow"
                      else allowlist.disallow(ctx.access, arg))
        await message.reply(text)

    @owner.callback_query(F.data.startswith("acc:"))
    async def owner_button(cb: CallbackQuery, ctx: AppContext) -> None:
        access = ctx.access
        assert access is not None
        target = _target(cb.data or "")
        if target is None or not ctx.owner.is_owner(cb.from_user.id) or target[0] not in OWNER_BUTTONS:
            await cb.answer()
            return
        action, uid = target
        msg = cb.message if isinstance(cb.message, Message) else None
        await OWNER_BUTTONS[action](cb, ctx, access, action, uid, msg)

    person = Router(name="access-person")
    person.message.filter(F.chat.type == "private", _person)
    person.callback_query.filter(_person)

    @person.message(Command("export"))
    async def export(message: Message, ctx: AppContext) -> None:
        assert ctx.access is not None and ctx.owner.id is not None
        data = await ctx.access.export(ctx.owner.id)
        await message.reply_document(BufferedInputFile(data, filename="planner-export.zip"),
                                     caption="твои данные: база SQLite и файлы")

    @person.message(Command("forget"))
    async def forget(message: Message) -> None:
        await message.reply(FORGET_ASK, reply_markup=kb([("Да, удалить всё", "acc:fg"), ("Нет", "acc:fgno")]))

    @person.callback_query(F.data.in_({"acc:yes", "acc:more", "acc:chat"}))
    async def old_agree(cb: CallbackQuery) -> None:
        await cb.answer()  # he agreed long ago: the old button must not spin

    @person.callback_query(F.data.startswith("wiz:"))
    async def wizard_button(cb: CallbackQuery) -> None:
        """An old wizard's button («wiz:<step>:<choice>»): the setup is in the app now, nothing changes."""
        try:
            await cb.answer(setup.GONE)
        except TelegramAPIError as exc:  # «query is too old»: the spinner only
            log.debug("an old wizard press was not answered (%s)", type(exc).__name__)

    @person.message(F.text & ~F.text.startswith("/"), _typed)
    async def wizard_words(message: Message, ctx: AppContext) -> None:
        """His reply to the wizard's message as the answer to its question (a name): the question after it comes as a
        new message under his, the answered copy stays above. Words that are no reply stay his deed."""
        access = ctx.access
        assert access is not None
        key = await wizard.typed(ctx, message.text or "", _under(message))
        if key is None:  # answered meanwhile (a double send)
            return
        reply = await access.wizard_press(ctx, key, wizard.TYPED + (message.text or "").strip())
        await ctx.kv.set(wizard.MSG, None)
        await access.go_on(ctx)
        if reply is not None and reply.after is not None:
            await reply.after(ctx)

    @person.callback_query(F.data.in_({"acc:fg", "acc:fgno"}))
    async def forget_button(cb: CallbackQuery, ctx: AppContext) -> None:
        access, uid = ctx.access, ctx.owner.id
        assert access is not None and uid is not None
        msg = cb.message if isinstance(cb.message, Message) else None
        if cb.data == "acc:fgno":
            await cb.answer()
            if msg is not None:
                await msg.edit_text("ничего не удаляю", reply_markup=None)
            return
        if not access.claim_forget(uid):  # a double tap: the first is already deleting (and waits for this one)
            await cb.answer(FORGETTING)
            return
        try:
            await cb.answer()
            if msg is not None:
                await msg.edit_text("удаляю…", reply_markup=None)
            await access.forget(uid)
        finally:
            access.release_forget(uid)

    router = Router(name="access")
    router.include_router(owner)
    router.include_router(person)
    return router
