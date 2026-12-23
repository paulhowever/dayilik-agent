"""Commands: /whoami /help /topic /topics /undo /what /glossary /settings /status /q /mute /unmute /memory."""

from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from planner.bot import handlers_tickets
from planner.bot.convert import resolve_topic, thread_of
from planner.cal import feed
from planner.context import AppContext
from planner.packs import default_for
from planner.services import access_log, groupchat, hints, rights, tickets
from planner.services.access import START
from planner.services.setting_save import save_setting
from planner.settings import REGISTRY, default_of, title_of, validate_setting
from planner.text import guest_settings, tone
from planner.text.glossary import parse_glossary
from planner.models import ItemStatus
from planner.text.dates import fmt_day, fmt_when, parse_date_input
from planner.text.ru import with_count
from planner.webapp.menu import OWNER_COMMANDS, current_url
from planner.webapp.menu import TEXT as SETTINGS_LABEL
from planner.topics import NO_LLM_ROLES, topic_role

log = logging.getLogger(__name__)

CORE_HELP = [
    "/week — неделя вперёд",
    "/whoami — chat_id, thread_id и user_id для настройки",
    "/topic <имя> — назначить текущему топику роль (summary, itmo, gym, …)",
    "/topics — известные топики",
    "/undo — откатить последнее действие",
    "/what — ответом на своё сообщение: что бот из него понял",
    "/glossary — ответом на сообщение: взять словарь сокращений из него; без ответа — показать",
    "/settings [ключ значение] — настройки (время рассылок, лимиты, тихие часы)",
    "/calendar — дела с датой в календаре телефона по секретной ссылке (подписка); /calendar off — выключить",
    "/memory — что бот запомнил по твоим просьбам в «бот» («запомни: …»); /memory -2 — забыть пункт",
    "/q <вопрос> — вопрос по истории («когда я последний раз сдавал лабу по стате?»), ответ в «бот»",
    "/status — вызовы и токены модели за сегодня и неделю, когда пришёл ваулт",
    "/mute <топик> [часы] и /unmute <топик> — тишина для проактивных сообщений",
    "/users — кто ещё в планере: заявки, отозвать, разблокировать",
    "/allow @ник — пустить его сразу после /start, без заявки; /allow — список, /disallow — убрать",
]
# Another person's /help is a map of five sections: the lines below, then the features'
# guest_help lines by their prefix («само:», «кинь:», «спроси:», «включи:»; a line with a command and no prefix goes to
# the section of its command in GUEST_HOME, else «Твоё»; one without a command — a kind of input — to «Что мне
# кидать»). {morning}, {deadlines}, {quiet} are his own.
SELF_DOING = "Что я делаю сам"
THROW = "Что мне кидать"
ASK = "Что спросить"
TURN_ON = "Включить"
YOURS = "Твоё"
GUEST_MAP: dict[str, list[str]] = {
    SELF_DOING: ["утро в {morning} — план дня; сроки — в {deadlines}; тихие часы {quiet}",
                 "напоминания «напомни в 18:00 …»"],
    THROW: ["дела, встречи, дедлайны своими словами — квитанция и «Не то»"],
    ASK: ["/day — сегодня и завтра, /day пт — один день; /week — неделя вперёд",
          "вопросы словами: «что завтра?», «какие сроки на неделе?»",
          "/what ответом на своё — что я понял; /undo — откатить"],
    TURN_ON: ["daylik (кнопка внизу) — время, тихие часы, рынки, память; /settings — то же текстом",
              "/calendar — твои дела с датой сами в календаре телефона"],
    YOURS: ["/memory — что я запомнил; /export — архив; /forget — удалить всё; "
            "/bug — пожаловаться владельцу; /tickets — мои обращения"],
}
GUEST_HOME = {"today": ASK, "dd": ASK, "pairs": ASK, "classes": ASK,
              "study": TURN_ON, "hide": TURN_ON, "unhide": TURN_ON}
GUEST_PREFIXES = {"само:": SELF_DOING, "кинь:": THROW, "спроси:": ASK, "включи:": TURN_ON}
GUEST_HELP = [line for lines in GUEST_MAP.values() for line in lines]  # the lines a feature need not repeat


def _prefixed(line: str) -> tuple[str, str]:
    """(prefix, the line without it) of a feature's guest_help line; the prefix is "" when it has none."""
    prefix = next((p for p in GUEST_PREFIXES if line.startswith(p)), "")
    return prefix, line.removeprefix(prefix).strip()


async def _times(ctx: AppContext) -> dict[str, object]:
    kv = ctx.kv
    quiet = str(await kv.get("quiet_hours") or "").replace("-", "–")
    return {"morning": await kv.get("morning_time"), "deadlines": await kv.get("deadlines_time"), "quiet": quiet}


async def guest_map(ctx: AppContext, feature_lines: list[str]) -> list[str]:
    """His full map («Все команды»): the five sections with his own times; a feature's line lands by its prefix, else
    by its command."""
    times = await _times(ctx)
    sections = {name: [line.format(**times) for line in lines] for name, lines in GUEST_MAP.items()}
    for line in feature_lines:
        prefix, line = _prefixed(line)
        command = _command_of(line)
        if not line:
            continue
        name = GUEST_PREFIXES.get(prefix) or (GUEST_HOME.get(command, YOURS) if command else THROW)
        sections[name].append(line)
    return [part for name, lines in sections.items() for part in (f"\n{name}" if name != SELF_DOING else name,
            *(f"• {line}" for line in lines))]


# /help first is a map on one screen: a guest's three lines with his times, the owner's
# six commands of his «/» menu; «Все команды» edits the same message into the full map (full_help)
GUEST_SHORT = ("Пиши как в «Избранное»: дела, сроки, фото расписания. Покажу, что записал; не то — жми «Не то».\n\n"
               "Сам пришлю: план дня в {morning}, сроки в {deadlines}, напоминания («напомни в 18:00 …»). "
               "Молчу {quiet}.\nСпросить можно словами: «что завтра?», «какие сроки на неделе?»")
ALL_COMMANDS = "Все команды"
HELP_ALL = "help:all"


# The owner's commands: his planner group's topics, his settings, history and the process status. Another person
# (planner/tenants.py) gets one line instead; his /help does not list them, nor a feature's line for one of them.
# /day and /week draw the update's own plan by code (services/days).
# /memory is everyone's: it reads and edits the kv of the update's own context (a person's own base).
MAIN_ONLY = ("topic", "topics", "settings", "q", "status", "mute", "unmute", "users", "allow", "disallow",
             "review")  # proactive's evening review; /routines and /month are everyone's (his own base)
NOT_YOURS = "эта команда пока только у владельца бота"


def _command_of(line: str) -> str:
    words = line.split()
    return words[0].lstrip("/") if words and words[0].startswith("/") else ""


async def _not_main(_event: object, ctx: AppContext) -> bool:
    """Not the process's host: MAIN_ONLY is his (the process status, access, his settings and history)."""
    return not ctx.runs_instance


async def not_yours(message: Message) -> None:
    await message.reply(NOT_YOURS)


# «/day ерунда»: what /day takes, one line (a day is read by code: text/dates, as a card's or a receipt's reply)
DAY_HINT = "/day — сегодня и завтра; один день — /day пт, /day завтра или /day 20.10; неделя — /week."


async def his_day(message: Message, command: CommandObject, ctx: AppContext) -> None:
    """/day: today and tomorrow; /day в пн, /day завтра, /day 20.10: that day alone, drawn as /day draws a day."""
    from planner.services.days import DAY, EMPTY, day_lines, days_text

    said = " ".join((command.args or "").split())
    if not said:
        await message.reply(await days_text(ctx, DAY))
        return
    today = ctx.clock.today()
    day = parse_date_input(said, today)
    if day is None:
        await message.reply(DAY_HINT)
        return
    label = {today: "Сегодня", today + timedelta(days=1): "Завтра"}.get(day)
    head = f"<b>{label}</b> · {fmt_day(day, today)}" if label else f"<b>{fmt_day(day, today)}</b>"
    await message.reply(f"🗓 {head}\n" + "\n".join(await day_lines(ctx, day) or [EMPTY]))


async def his_week(message: Message, ctx: AppContext) -> None:
    from planner.services.days import WEEK, days_text

    await message.reply(await days_text(ctx, WEEK))


async def whoami(message: Message, ctx: AppContext) -> None:
    # In setup mode anyone may call /whoami, so nothing is learned or stored then.
    configured = not ctx.settings.setup_mode and ctx.owner.chat_id is not None
    # another person's private chat has no topic roles: «роль топика: private» would mean nothing to him
    topic = await resolve_topic(ctx, message) if configured and ctx.forum else None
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


async def calendar_help(ctx: AppContext) -> list[str]:
    """iCloud lines of /help: the public «Занятость» and items the calendar gave up on (retried on their next edit)."""
    if not ctx.calendar.enabled:
        return []
    lines = []
    if await ctx.kv.get("busy_calendar"):
        lines.append("«Занятость» в iCloud — только «Занят» (пары, фокус, тренировки, собесы): открыть всем — iPhone → "
                     "Календарь → ⓘ у «Занятость» → Публичный календарь; выключить — /settings busy_calendar off")
    failed = await ctx.items.calendar_failed_count()
    if failed:
        lines.append(f"⚠️ календарь: {failed} пункт(ов) не записалось после повторов — поправь их, бот попробует снова")
    return lines


async def help_(message: Message, command: CommandObject, ctx: AppContext, bot: Bot) -> None:
    if command.command == "start" and (command.args or "").strip() == "settings" and message.chat.type == "private":
        await reply_with_entry(message, ctx, bot, "Настройки")  # the deep link of «Открыть daylik» in a group
        return
    if command.command == "start" and not ctx.runs_instance:  # a guest already in: the map is /help's
        sent = await message.reply(START)
        if ctx.access is not None:
            await ctx.access.start_copy(ctx, sent.message_id)
            await ctx.access.ask_again(ctx)
        return
    await short_help(message, ctx, bot)


# «/dd важное»: one line under the short map, for whoever has /dd in his map
DD_IMPORTANT = "/dd важное — только важные дела, с «!»"


async def dd_important(ctx: AppContext) -> str:
    """The line for his short map: the owner's always lists /dd, a guest's only with a feature's /dd line."""
    if ctx.runs_instance:
        return DD_IMPORTANT
    for feature in ctx.features:
        if any(_command_of(_prefixed(line)[1]) == "dd" for line in await feature.guest_help(ctx)):
            return DD_IMPORTANT
    return ""


async def short_help(message: Message, ctx: AppContext, bot: Bot) -> None:
    """The map of /help and «что ты умеешь?» (one door): the short map, then «Ещё не
    пробовал» — up to three of his own features he has not used yet (services/hints, code, no model)."""
    if ctx.runs_instance:
        text = "\n".join(f"/{name} — {about}" for name, about in OWNER_COMMANDS)
    else:
        text = GUEST_SHORT.format(**await _times(ctx))
    if dd := await dd_important(ctx):
        text += "\n" + dd
    text += await hints.not_tried_block(ctx)
    settings = await app_entry(message, ctx, bot, SETTINGS_LABEL)  # none without the app's address
    row = [*(settings.inline_keyboard[0] if settings else []),
           InlineKeyboardButton(text=ALL_COMMANDS, callback_data=HELP_ALL)]
    await message.reply(escape(text), reply_markup=InlineKeyboardMarkup(inline_keyboard=[row]))


async def full_help(ctx: AppContext) -> str:
    """The full map, the long list: the host's list (MAIN_ONLY too: _not_main), a guest's five sections."""
    if ctx.runs_instance:
        lines = list(CORE_HELP)
        for feature in ctx.features:
            lines += feature.help()
        lines += await calendar_help(ctx)
    else:
        feature_lines: list[str] = []
        for feature in ctx.features:
            feature_lines += [line for line in await feature.guest_help(ctx)
                              if _command_of(_prefixed(line)[1]) not in MAIN_ONLY]
        lines = await guest_map(ctx, feature_lines)
    return "\n".join(escape(line) for line in lines)


HELP_LIMIT = 3900  # a Telegram message is 4096 (UTF-16 units); the owner's full list with every feature is longer


def _parts(text: str) -> list[str]:
    """The text in messages under HELP_LIMIT, cut at whole lines."""
    parts: list[str] = []
    for line in text.split("\n"):
        if parts and len(parts[-1]) + 1 + len(line) <= HELP_LIMIT:
            parts[-1] += "\n" + line
        else:
            parts.append(line)
    return parts


async def on_help_all(query: CallbackQuery, ctx: AppContext) -> None:
    """«Все команды»: the same message becomes the full map (the rest of a long one follows it, at whole lines);
    «daylik» stays under it."""
    await query.answer()
    shown = query.message if isinstance(query.message, Message) else None
    if shown is None:
        return
    kept = [[b for b in row if b.callback_data != HELP_ALL]
            for row in (shown.reply_markup.inline_keyboard if shown.reply_markup else [])]
    kept = [row for row in kept if row]
    markup = InlineKeyboardMarkup(inline_keyboard=kept) if kept else None
    first, *rest = _parts(await full_help(ctx))
    try:
        await shown.edit_text(first, reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc):  # pressed twice: the map is already there
            return
        raise
    for part in rest:
        await shown.answer(part)


async def bind_topic(message: Message, command: CommandObject, ctx: AppContext) -> None:
    if not ctx.owner.in_planner(message.chat.id):  # elsewhere there is no thread: it would rebind the planner's General
        await message.reply("/topic работает в топике группы-планера: напиши его там.")
        return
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
    from planner.services import parse_misses

    capture_row = await parse_misses.recorded_capture(ctx, await ctx.journal.last_group())  # the owner's only
    restored, settings, stale, kept = await ctx.actions.undo_last()
    if restored and capture_row is not None:
        await parse_misses.keep(ctx, capture_row, "undo")
    if not restored and not settings and not stale and not kept:
        await message.reply(await tone.said(ctx.kv, "undo_none"))
        return
    what = [f"«{escape(i.title)}»" for i in restored[:5]] + [f"настройка «{escape(title_of(k))}»" for k in settings]
    lines = [f"↩️ Откатил: {', '.join(what)}"] if what else []
    lines += [f"Не откатил настройку «{escape(title_of(k))}»: ключ уже поменяли." for k in stale]
    lines += [f"Не могу откатить «{escape(i.title)}»: после тебя его уже поменяли (синхронизация)." for i in kept[:5]]
    await message.reply("\n".join(lines))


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


GLOSSARY_NONE = "В этом сообщении нет строк вида «вычгем = вычислительная геометрия»."
GLOSSARY_SAVED = "Словарь обновлён: {n} шт. Правки этого сообщения тоже подхвачу."
# Another person: no subject of the owner's, and an edit of his message in his private chat is no glossary edit
# (it is read only when it is news already in his plan: services/capture_edits)
GLOSSARY_NONE_PERSON = "В этом сообщении нет строк вида «др = день рождения»."
GLOSSARY_SAVED_PERSON = "Словарь обновлён: {n} шт. Поменять — пришли новый список и ответь на него /glossary."


async def glossary(message: Message, ctx: AppContext) -> None:
    if await resolve_topic(ctx, message) in NO_LLM_ROLES:  # the docs topic is closed to the bot, even on a command
        await message.reply("этот топик бот не читает")
        return
    source = message.reply_to_message
    if source is not None and (source.text or source.caption) and source.forum_topic_created is None:
        entries = parse_glossary(source.text or source.caption or "")
        if not entries:
            await message.reply(GLOSSARY_NONE if ctx.forum else GLOSSARY_NONE_PERSON)
            return
        await ctx.glossary.upsert_many(entries, source="pinned")
        await ctx.kv.set("glossary_msg_id", source.message_id)
        saved = GLOSSARY_SAVED if ctx.forum else GLOSSARY_SAVED_PERSON
        await message.reply(saved.format(n=len(entries)))
        return
    entries = await ctx.glossary.all()
    await message.reply("\n".join(f"{escape(k)} = {escape(v)}" for k, v in entries.items()) or "Словарь пуст.")


# «key value», or «key = value» as the listing shows it: one «=» right after the key is not part of the value
_SETTING_ARGS = re.compile(r"([^\s=]+)\s*=?\s*(.*)", re.S)


async def settings_answer(ctx: AppContext, args: str) -> str:
    """/settings — list; /settings key — show it (nothing is saved); /settings key value — change it.
    A setting is cleared only explicitly: [], "" or off."""
    args = args.strip()
    if not args:
        current = await ctx.kv.all()
        lines = [f"{k} = {json.dumps(current[k], ensure_ascii=False)}" for k in rights.visible_keys(ctx)]
        return "<pre>" + escape("\n".join(lines)) + "</pre>"
    key, raw = _SETTING_ARGS.match(args).groups()  # type: ignore[union-attr]  # it matches any non-empty text
    if not raw:
        if not rights.can_edit(ctx, key):
            return f"Нет такой настройки: {escape(key)}"
        now = json.dumps(await ctx.kv.get(key), ensure_ascii=False)
        default = json.dumps(default_for(ctx, key), ensure_ascii=False)
        doc = REGISTRY[key].doc
        if doc:
            default += f" — {doc}"
        return f"{escape(key)} = {escape(now)}\n<i>по умолчанию: {escape(default)}</i>"
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = raw
    if value == "off" and isinstance(default_of(key), list):
        value = []
    try:
        value = validate_setting(key, value, await ctx.kv.get(key))
    except ValueError as exc:
        return f"Не сохранил {escape(key)}: {escape(str(exc))}"
    notes = await save_setting(ctx, key, value)
    return "\n".join([f"{escape(key)} = {escape(json.dumps(value, ensure_ascii=False))}", *notes])


OPEN_SETTINGS = "Открыть daylik"
APP_UNAVAILABLE = "приложение сейчас недоступно"


async def app_entry(message: Message, ctx: AppContext, bot: Bot,
                    label: str = OPEN_SETTINGS) -> InlineKeyboardMarkup | None:
    """The way into the Mini App: a web_app button in the private chat, in a group (it has no
    web_app buttons) a link to the bot's private chat that /start settings answers. None: the app is off or has no
    address now. The address lives inside the button only, never in a text."""
    url = await current_url(ctx.settings)
    if url is None:
        return None
    if message.chat.type == "private":
        button = InlineKeyboardButton(text=label, web_app=WebAppInfo(url=url))
    else:
        name = (await bot.me()).username
        if not name:
            return None
        button = InlineKeyboardButton(text=label, url=f"https://t.me/{name}?start=settings")
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


async def reply_with_entry(message: Message, ctx: AppContext, bot: Bot, text: str) -> None:
    markup = await app_entry(message, ctx, bot)
    await message.reply(text if markup else f"{text}\n\n<i>{APP_UNAVAILABLE}</i>", reply_markup=markup)


async def settings_cmd(message: Message, command: CommandObject, ctx: AppContext, bot: Bot) -> None:
    text = await settings_answer(ctx, command.args or "")
    if command.args:
        await message.reply(text)
    else:
        await reply_with_entry(message, ctx, bot, text)


# Another person's /settings: these keys of his own base only, in his words (text/guest_settings). The
# time zone is the server's one (Moscow) for everybody: one clock runs the scheduler and every date, so it is not his
# to change here.
GUEST_SETTINGS = guest_settings.DOCS


def _guest_value(key: str, raw: str) -> object:
    """His value as it is stored (a list stays a list: study_hide); ValueError with what he should write instead."""
    value = guest_settings.time_of_day(raw) if key in guest_settings.TIMES else raw
    if value == "off" and isinstance(default_of(key), list):
        return []
    try:
        if value is None:
            raise ValueError(key)
        return validate_setting(key, value)
    except ValueError as exc:
        raise ValueError(guest_settings.FORMATS[key]) from exc


async def guest_settings_answer(ctx: AppContext, args: str) -> str:
    key, _, raw = args.strip().partition(" ")
    raw = raw.strip()
    shown = guest_settings.shown
    if rights.can_edit(ctx, key) and not raw:  # one of his: what it is, its default and how to change it
        return (f"{key} = {escape(shown(await ctx.kv.get(key)))} — {GUEST_SETTINGS[key]}\n"
                f"<i>по умолчанию {escape(shown(default_for(ctx, key)))}; поменять: /settings {key} "
                f"{guest_settings.EXAMPLES[key]}</i>")
    if rights.can_edit(ctx, key):
        try:
            value = _guest_value(key, raw)
        except ValueError as exc:
            return f"Не сохранил: {escape(str(exc))}."
        if await ctx.kv.get(key) == value:
            return guest_settings.unchanged(key, escape(shown(value)))
        notes = await save_setting(ctx, key, value)
        return "\n".join([guest_settings.changed(key, escape(shown(value))), *notes])
    keys = await guest_settings.open_keys(ctx.kv, [k for k in GUEST_SETTINGS if k in REGISTRY])  # study_hide: joined
    lines = [f"{k} = {escape(shown(await ctx.kv.get(k)))} — {GUEST_SETTINGS[k]}" for k in keys]
    return ("<b>Твои настройки</b>\n" + "\n".join(lines)
            + "\n\n<i>Поменять: /settings morning_time 08:30, /settings quiet_hours 00:00-08:00. Время московское.</i>")


async def guest_settings_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
    await message.reply(await guest_settings_answer(ctx, command.args or ""))


def _tokens(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _version_line(ctx: AppContext) -> str | None:
    """The build deploy/autoupdate.sh wrote to data/.version («version sha subject»); none when run locally."""
    try:
        raw = ctx.shared_path(".version").read_text(encoding="utf-8").split(maxsplit=2)
    except OSError:
        return None
    if not raw:
        return None
    line = f"Версия: {escape(raw[0], quote=False)}"
    if len(raw) > 1:
        line += f" ({escape(raw[1], quote=False)})"
    if len(raw) > 2:
        line += f" — {escape(raw[2].strip(), quote=False)}"
    if ctx.shared_path(".pinned").exists():
        line += "\n⏪ откат, автодеплой на паузе (deploy/rollback.sh off)"
    return line


VAULT_STALE = timedelta(hours=48)  # the Mac sends it hourly: two days of silence means the sync is broken


async def _vault_line(ctx: AppContext) -> str:
    """When the owner's Obsidian pages last came from his Mac and how many are indexed (the sync is alive)."""
    synced = ctx.vault.synced_at()
    if synced is None:
        return "Ваулт: ещё не приходил"
    count = await ctx.vault.count()
    local = ctx.clock.local(synced)
    stale = "⚠️ " if ctx.clock.now() - synced > VAULT_STALE else ""
    return f"{stale}Ваулт: {with_count(count, 'страница', 'страницы', 'страниц')}, пришёл {local:%d.%m %H:%M}"


async def status_answer(ctx: AppContext) -> str:
    """Paid calls against the daily limit, tokens per model (today and 7 days) and empty GigaChat pools."""
    today = ctx.clock.today()
    calls = await ctx.usage.calls_on(today)
    paid = await ctx.llm.paid_calls_today()
    by = ", ".join(f"{escape(k)} {v}" for k, v in sorted(calls.items()))
    lines = ["📊 <b>Статус</b>", f"Модель сегодня: {paid} из {ctx.settings.paid_daily_limit} вызовов"
             + (f" ({by})" if by else "")]
    for label, start in (("Токены сегодня", today), ("Токены за 7 дней", today - timedelta(days=6))):
        tokens = await ctx.usage.tokens_between(start, today)
        if not tokens:
            lines.append(f"{label}: нет данных")
            continue
        cached = await ctx.usage.precached_between(start, today)
        lines.append(f"{label}:")
        lines += [f"• {escape(model)}: {_tokens(p + c)} (вход {_tokens(p)}, выход {_tokens(c)}"
                  + (f", кэш {_tokens(cached[model])}" if cached.get(model) else "") + ")"
                  for model, (p, c) in tokens.items()]
    chat = await groupchat.spend_line(ctx)
    if chat:
        lines.append(chat)
    empty = sorted({m for p in getattr(ctx.llm, "providers", {}).values() for m in getattr(p, "exhausted", ())})
    if empty:
        lines.append("⚠️ Пусты пулы: " + ", ".join(escape(m) for m in empty))
    lines += await ctx.metrics.status_lines()
    lines.append(await _vault_line(ctx))
    version = _version_line(ctx)
    if version:
        lines.append(version)
    return "\n".join(lines)


async def status_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
    week = ctx.extras.get("status_week")  # devpulse's weekly line, when the feature is loaded
    if week is not None and (command.args or "").strip().lower() == "week":
        await message.reply(await week(ctx))
        return
    await message.reply(await status_answer(ctx))


async def q_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
    """/q from any topic: the question goes to the «бот» chat model with a hint to use a history tool."""
    from planner.services import assistant
    from planner.services.chat import FORWARDED

    question = (command.args or "").strip()
    if not question:
        await message.reply("Пример: /q когда я последний раз сдавал лабу по стате?")
        return
    await ctx.metrics.note("assistant", "question")
    in_group = ctx.owner.in_planner(message.chat.id)
    thread = await ctx.bot_thread() if in_group else message.message_thread_id
    await assistant.reply(ctx, question, chat_id=message.chat.id, thread_id=thread,
                          reply_to=message.message_id if thread == message.message_thread_id else None,
                          ask_history=True, said=FORWARDED + question if message.forward_origin is not None else None)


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


async def memory_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
    from planner.services.chat_actions import memory_command

    text = await memory_command(ctx, command.args or "")
    if rights.is_person(ctx) and not (command.args or "").strip():  # another person's: who looked
        text += "\n\n" + await access_log.summary(ctx)
    await message.reply(text)


async def calendar_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
    """Everyone's: his own feed (cal/feed.py) on the bot's permanent address only (WEBAPP_URL, not a quick tunnel)."""
    base = ctx.settings.webapp_url if ctx.settings.webapp_port else ""
    text = await feed.answer(ctx, command.args or "", base=base, private=message.chat.type == "private")
    await message.reply(escape(text))


def build_router() -> Router:
    """Commands first in the dispatcher, so features never swallow them.
    A fresh router per call: an aiogram router can be attached to one dispatcher only."""
    router = Router(name="core-commands")
    router.message.register(his_day, Command("day", "день"))  # the owner's too: his plan, today and tomorrow
    router.message.register(his_week, Command("week", "неделя"))  # everyone's plan, seven days from today
    router.message.register(handlers_tickets.on_bug, Command("bug"))  # everyone's (services/tickets)
    router.message.register(handlers_tickets.on_tickets, Command("tickets"))  # his own; the owner's: all open
    router.callback_query.register(handlers_tickets.on_ticket_button, F.data.regexp(r"^tk:[rcq]:\d+$"))
    router.callback_query.register(handlers_tickets.on_preview_button, F.data.in_({tickets.SEND, tickets.ONLY}))
    router.message.register(handlers_tickets.on_bot_forward, handlers_tickets.is_bot_forward)
    router.callback_query.register(handlers_tickets.on_forward_button, F.data.in_({handlers_tickets.YES,
                                                                                    handlers_tickets.NO}))
    router.message.register(guest_settings_cmd, Command("settings"), _not_main)
    router.message.register(not_yours, Command(*MAIN_ONLY), _not_main)
    router.message.register(whoami, Command("whoami"))
    router.message.register(help_, Command("help", "start"))
    router.callback_query.register(on_help_all, F.data == HELP_ALL)
    router.message.register(bind_topic, Command("topic"))
    router.message.register(list_topics, Command("topics"))
    router.message.register(undo, Command("undo"))
    router.message.register(what, Command("what"))
    router.message.register(glossary, Command("glossary"))
    router.message.register(settings_cmd, Command("settings"))
    router.message.register(status_cmd, Command("status"))
    router.message.register(q_cmd, Command("q"))
    router.message.register(mute, Command("mute"))
    router.message.register(unmute, Command("unmute"))
    router.message.register(memory_cmd, Command("memory"))
    router.message.register(calendar_cmd, Command("calendar", "календарь"))
    return router
