
from __future__ import annotations

import json
import logging
from datetime import timedelta
from html import escape

from aiogram import Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from planner.bot.convert import resolve_topic, thread_of
from planner.context import AppContext
from planner.repo.misc import DEFAULT_SETTINGS, INTERNAL_SETTINGS, validate_setting
from planner.text.glossary import parse_glossary
from planner.models import ItemStatus
from planner.text.dates import fmt_when
from planner.topics import topic_role

log = logging.getLogger(__name__)

CORE_HELP = [
    "/whoami — chat_id, thread_id и user_id для настройки",
    "/topic <имя> — назначить текущему топику роль (summary, itmo, gym, …)",
    "/topics — известные топики",
    "/undo — откатить последнее действие",
    "/what — ответом на своё сообщение: что бот из него понял",
    "/glossary — ответом на сообщение: взять словарь сокращений из него; без ответа — показать",
    "/settings [ключ значение] — настройки (время рассылок, лимиты, тихие часы)",
    "…",
    "/memory — что бот запомнил по твоим просьбам в «бот» («запомни: …»); /memory -2 — забыть пункт",
    "…",
    "/mute <топик> [часы] и /unmute <топик> — тишина для проактивных сообщений",
]


async def whoami(message: Message, ctx: AppContext) -> None:
    # In setup mode anyone may call /whoami, so nothing is learned or stored then.
    configured = not ctx.settings.setup_mode and ctx.settings.planner_chat_id is not None
    topic = await resolve_topic(ctx, message) if configured else None
    user = message.from_user
    lines = [
        f"chat_id: <code>{message.chat.id}</code>",
        f"thread_id: <code>{thread_of(message)}</code>",
        f"user_id: <code>{user.id if user else None}</code>",
    ]
    if topic:
        lines.append(f"роль топика: {escape(topic)}")
    # Ids are not message text: also print them, so setup works even when the bot can't answer here.
    log.info("whoami: chat_id=%s thread_id=%s user_id=%s", message.chat.id, thread_of(message),
             user.id if user else None)
    try:
        await message.reply("\n".join(lines))
    except TelegramBadRequest as exc:
        hint = "топик закрыт: сделай бота админом группы" if "TOPIC_CLOSED" in str(exc) else str(exc)
        log.warning("whoami: can't reply in chat %s (%s); ids are in the line above", message.chat.id, hint)


async def help_(message: Message, ctx: AppContext) -> None:
    lines = list(CORE_HELP)
    for feature in ctx.features:
        lines += feature.help()
    await message.reply("\n".join(escape(line) for line in lines))


async def bind_topic(message: Message, command: CommandObject, ctx: AppContext) -> None:
    name = (command.args or "").strip()
    if not name:
        await message.reply("Напиши роль: /topic itmo")
        return
    topic = await ctx.topics.upsert(thread_of(message), name, topic_role(name))
    await message.reply(f"Топик привязан к роли «{escape(topic.role)}».")


async def list_topics(message: Message, ctx: AppContext) -> None:
    topics = await ctx.topics.all()
    if not topics:
        await message.reply("Пока не знаю ни одного топика: напиши что-нибудь в каждом или используй /topic.")
        return
    await message.reply("\n".join(f"{t.thread_id}: {escape(t.name)} → {escape(t.role)}" for t in topics))


async def undo(message: Message, ctx: AppContext) -> None:
    restored = await ctx.actions.undo()
    if not restored:
        await message.reply("Нечего откатывать.")
        return
    titles = ", ".join(f"«{escape(i.title)}»" for i in restored[:5])
    await message.reply(f"↩️ Откатил: {titles}")


async def what(message: Message, ctx: AppContext) -> None:
    """What the bot understood from a message (silent mode has no cards to look at)."""
    source = message.reply_to_message
    if source is None or source.forum_topic_created is not None:
        await message.reply("Ответь командой /what на своё сообщение с задачами.")
        return
    items = [i for i in await ctx.items.by_source(source.chat.id, source.message_id) if i.status != ItemStatus.DROPPED]
    if not items:
        await message.reply("Из этого сообщения задач не понял.")
        return
    today = ctx.clock.today()
    marks = {ItemStatus.DONE: "✔️ ", ItemStatus.PROPOSED: "❔ "}
    lines = [f"{marks.get(i.status, '')}{escape(i.title)} — {fmt_when(i.start_at, i.end_at, i.all_day, today)}"
             for i in items]
    await message.reply("\n".join(lines) + "\n\nНе так — поправь своё сообщение, бот перечитает строки. /undo — откат.")


async def glossary(message: Message, ctx: AppContext) -> None:
    source = message.reply_to_message
    if source is not None and (source.text or source.caption) and source.forum_topic_created is None:
        entries = parse_glossary(source.text or source.caption or "")
        if not entries:
            await message.reply("В этом сообщении нет строк вида «вычгем = вычислительная геометрия».")
            return
        await ctx.glossary.upsert_many(entries, source="pinned")
        await ctx.kv.set("glossary_msg_id", source.message_id)
        await message.reply(f"…{len(entries)}…")
        return
    entries = await ctx.glossary.all()
    await message.reply("\n".join(f"{escape(k)} = {escape(v)}" for k, v in entries.items()) or "Словарь пуст.")


async def settings_answer(ctx: AppContext, args: str) -> str:
    """/settings — list; /settings key — show it (nothing is saved); /settings key value — change it.
    A setting is cleared only explicitly: [], "" or off."""
    args = args.strip()
    if not args:
        current = await ctx.kv.all()
        lines = [f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in sorted(current.items())
                 if k in DEFAULT_SETTINGS and k not in INTERNAL_SETTINGS]
        return "<pre>" + escape("\n".join(lines)) + "</pre>"
    key, _, raw = args.partition(" ")
    raw = raw.strip()
    if not raw:
        if key not in DEFAULT_SETTINGS or key in INTERNAL_SETTINGS:
            return f"Нет такой настройки: {escape(key)}"
        now = json.dumps(await ctx.kv.get(key), ensure_ascii=False)
        default = json.dumps(DEFAULT_SETTINGS[key], ensure_ascii=False)
        return f"{escape(key)} = {escape(now)}\n<i>по умолчанию: {escape(default)}</i>"
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = raw
    if value == "off" and isinstance(DEFAULT_SETTINGS.get(key), list):
        value = []
    try:
        value = validate_setting(key, value)
    except ValueError as exc:
        return f"Не сохранил {escape(key)}: {escape(str(exc))}"
    await ctx.kv.set(key, value)
    if ctx.scheduler is not None:
        await ctx.scheduler.reschedule()
    if key == "classes" and any(f.name == "schedule" for f in ctx.features):
        from planner.features.schedule.service import sync_weekly

        await sync_weekly(ctx)
    return f"{escape(key)} = {escape(json.dumps(value, ensure_ascii=False))}"


async def settings_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
    await message.reply(await settings_answer(ctx, command.args or ""))


async def mute(message: Message, command: CommandObject, ctx: AppContext) -> None:
    parts = (command.args or "").split()
    if not parts:
        await message.reply("Пример: /mute gym 24 (часы; без числа — пока не /unmute)")
        return
    role = topic_role(parts[0])
    until = None
    if len(parts) > 1 and parts[1].isdigit():
        until = ctx.clock.now() + timedelta(hours=int(parts[1]))
    await ctx.mutes.mute(role, until)
    await message.reply(f"Тишина для «{escape(role)}»" + (f" до {until:%d.%m %H:%M}" if until else "") + ".")


async def unmute(message: Message, command: CommandObject, ctx: AppContext) -> None:
    role = topic_role((command.args or "").strip() or "summary")
    await ctx.mutes.unmute(role)
    await message.reply(f"«{escape(role)}» снова говорит.")



async def _bot_topic_clip(message: Message, ctx: AppContext) -> bool:
    from planner.services.sounds import clip_of

    return clip_of(message) is not None and await resolve_topic(ctx, message) == "bot"


async def on_clip(message: Message, ctx: AppContext) -> None:
    from planner.services import sounds

    unique_id, file_id, kind, title = sounds.clip_of(message)  # type: ignore[misc]
    added = await sounds.add(ctx, unique_id, file_id, kind, title)
    total = await sounds.count(ctx)
    note = f"🔊 «{escape(title)}…{total})" if added else f"…{total})"
    await ctx.tg.send(note, thread_id=thread_of(message), reply_to=message.message_id, chat_id=message.chat.id)


async def sounds_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
    from planner.services import sounds

    if (command.args or "").strip().lower() in ("clear", "…"):
        n = await sounds.clear(ctx)
        await message.reply(f"…{n}.")
        return
    names = await sounds.titles(ctx)
    if not names:
        await message.reply("…")
        return
    lines = [f"…{len(names)})</b>"] + [f"• {escape(n)}" for n in names[:30]]
    lines.append("…")
    await message.reply("\n".join(lines))


async def watch_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
    from planner.services.sheetwatch import availability, favorites_of, sheet_id

    urls = list(await ctx.kv.get("watch_sheets") or [])
    args = (command.args or "").split()
    if len(args) >= 2 and args[0] == "add":
        if sheet_id(args[1]) is None:
            await message.reply("…")
            return
        if args[1] not in urls:
            urls.append(args[1])
            await ctx.kv.set("watch_sheets", urls)
        await message.reply("…"
                            "…")
        return
    if len(args) == 2 and args[0] == "rm" and args[1].isdigit() and 1 <= int(args[1]) <= len(urls):
        urls.pop(int(args[1]) - 1)
        await ctx.kv.set("watch_sheets", urls)
        await message.reply("…")
        return
    if args and args[0] == "fav":
        favs = await favorites_of(ctx)
        for name in args[1:]:
            match = next((f for f in favs if f.lower() == name.lower()), None)
            favs.remove(match) if match else favs.append(name)
        await ctx.kv.set("watch_teachers", favs)
        await message.reply("…" + (", ".join(escape(f) for f in favs) or "…")
                            + "…")
        return
    if not urls:
        await message.reply("…")
        return
    lines = ["…"]
    for n, url in enumerate(urls, 1):
        lines.append(f"{n}. {escape(url)}")
        lines += [f"   {line}" for line in await availability(ctx, url)]
    lines.append("…")
    await message.reply("\n".join(lines), disable_web_page_preview=True)


async def memory_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
    from planner.services.chat_actions import memory_command

    await message.reply(await memory_command(ctx, command.args or ""))


def build_router() -> Router:
    """Commands first in the dispatcher, so features never swallow them.
    A fresh router per call: an aiogram router can be attached to one dispatcher only."""
    router = Router(name="core-commands")
    router.message.register(whoami, Command("whoami"))
    router.message.register(help_, Command("help", "start"))
    router.message.register(bind_topic, Command("topic"))
    router.message.register(list_topics, Command("topics"))
    router.message.register(undo, Command("undo"))
    router.message.register(what, Command("what"))
    router.message.register(glossary, Command("glossary"))
    router.message.register(settings_cmd, Command("settings"))
    router.message.register(mute, Command("mute"))
    router.message.register(unmute, Command("unmute"))
    router.message.register(on_clip, _bot_topic_clip)
    router.message.register(sounds_cmd, Command("sounds"))
    router.message.register(watch_cmd, Command("watch"))
    router.message.register(memory_cmd, Command("memory"))
    return router
