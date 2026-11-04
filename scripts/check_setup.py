
from __future__ import annotations

import asyncio
import imaplib
import sys
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from planner.config import Settings
from planner.features.myitmo.client import ItmoAuthError, ItmoUnavailable, MyItmoClient

OK, WARN, FAIL, SKIP = "✅", "⚠️", "❌", "➖"


@dataclass
class Result:
    status: str
    area: str
    text: str


Check = Callable[[Settings], Awaitable[list[Result]]]


# --- Telegram -----------------------------------------------------------------------------


async def check_telegram(s: Settings) -> list[Result]:
    if not s.bot_token:
        return [Result(FAIL, "Telegram", "BOT_TOKEN пуст: создай бота в @BotFather (/newbot)")]
    from aiogram import Bot
    from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError

    out: list[Result] = []
    bot = Bot(s.bot_token)
    try:
        me = await bot.get_me()
        out.append(Result(OK, "Telegram", f"бот @{me.username}"))
        if s.owner_id is not None and s.planner_chat_id is None:
            out.append(Result(OK, "Telegram", "соло-режим: PLANNER_CHAT_ID пуст, всё — в личке с ботом"))
            return out
        if me.can_read_all_group_messages:  # a group is (or may be) used: the bot must see its messages
            out.append(Result(OK, "Telegram", "privacy mode выключен, бот видит сообщения группы"))
        else:
            out.append(Result(FAIL, "Telegram", "privacy mode включён: @BotFather → /setprivacy → бот → Disable"))
        if s.owner_id is None:
            out.append(Result(WARN, "Telegram", "OWNER_ID пуст: запусти бота, напиши ему /whoami в личку и впиши "
                                                "…"))
            return out
        chat = await bot.get_chat(s.planner_chat_id)
        if chat.is_forum:
            out.append(Result(OK, "Telegram", f"группа «{chat.title}» с топиками"))
        else:
            out.append(Result(WARN, "Telegram", f"в группе «{chat.title}» не включены топики"))
        member = await bot.get_chat_member(s.planner_chat_id, me.id)
        if member.status == "administrator":
            out.append(Result(OK, "Telegram", "бот админ"))
        else:
            out.append(Result(WARN, "Telegram", "бот не админ: перенос из General не заработает"))
    except TelegramUnauthorizedError:
        out.append(Result(FAIL, "Telegram", "Telegram не принял BOT_TOKEN"))
    except TelegramAPIError as exc:
        out.append(Result(FAIL, "Telegram", f"ошибка API ({type(exc).__name__}…"))
    except httpx.HTTPError as exc:  # pragma: no cover - network
        out.append(Result(FAIL, "Telegram", f"нет связи с api.telegram.org ({type(exc).__name__})"))
    finally:
        await bot.session.close()
    return out


# --- LLM ---------------------------------------------------------------------------------------


async def _check_gigachat(s: Settings) -> Result:
    from planner.llm.base import LLMError
    from planner.llm.gigachat_provider import GigaChatProvider

    provider = GigaChatProvider(s.gigachat_auth_key or "", scope=s.gigachat_scope, base_url=s.gigachat_base_url,
                                ca_bundle=s.gigachat_ca_bundle)
    try:
        models = await provider.list_models()
    except LLMError as exc:
        return Result(FAIL, "GigaChat", f"не удалось получить токен или список моделей: {exc}")
    finally:
        await provider.aclose()
    if s.gigachat_model not in models:
        return Result(WARN, "GigaChat", f"модели {s.gigachat_model} нет в доступных: {', '.join(models)}")
    return Result(OK, "GigaChat", f"ключ принят, модель {s.gigachat_model} доступна")


async def _check_anthropic(s: Settings) -> Result:
    """One tiny structured request (it checks key, model, structured output and balance at once)."""
    import anthropic

    where = s.anthropic_base_url or "api.anthropic.com"
    client = anthropic.AsyncAnthropic(api_key=s.anthropic_api_key, base_url=s.anthropic_base_url, timeout=30.0)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
              "additionalProperties": False}
    try:
        await client.messages.create(
            model=s.anthropic_model, max_tokens=32, messages=[{"role": "user", "content": "ok: true"}],
            output_config={"format": {"type": "json_schema", "schema": schema}, "effort": "low"},  # type: ignore[arg-type]
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        return Result(FAIL, "Claude", f"ключ не принят ({where})")
    except anthropic.APIConnectionError:
        return Result(FAIL, "Claude", f"{where} недоступен с этой машины")
    except anthropic.APIStatusError as exc:
        return Result(FAIL, "Claude", f"{where} ответил {exc.status_code} на пробный запрос к {s.anthropic_model} "
                                      "(модель, structured output или баланс)")
    finally:
        await client.close()
    return Result(OK, "Claude", f"пробный запрос с structured output к {s.anthropic_model} прошёл ({where})")


async def check_llm(s: Settings) -> list[Result]:
    """Every LLM key that is set is checked; LLM_ORDER says which one the bot tries first."""
    out: list[Result] = []
    if s.anthropic_api_key:
        out.append(await _check_anthropic(s))
    if s.gigachat_auth_key:
        out.append(await _check_gigachat(s))
    if not out:
        out.append(Result(FAIL, "LLM", "нет ни ANTHROPIC_API_KEY, ни GIGACHAT_AUTH_KEY: сообщения станут карточками "
                                       "без разбора"))
    return out


# --- iCloud ------------------------------------------------------------------------------------


def _list_calendars(s: Settings) -> list[str]:
    import caldav

    client = caldav.DAVClient(url=s.caldav_url, username=s.icloud_username, password=s.icloud_app_password)
    return [c.get_display_name() or "" for c in client.principal().calendars()]


async def check_icloud(s: Settings) -> list[Result]:
    if not s.calendar_configured:
        return [Result(WARN, "iCloud", "ICLOUD_USERNAME / ICLOUD_APP_PASSWORD пусты: календарь выключен")]
    try:
        names = await asyncio.to_thread(_list_calendars, s)
    except Exception as exc:
        hint = "логин или пароль приложения не приняты" if "Authoriz" in type(exc).__name__ else type(exc).__name__
        return [Result(FAIL, "iCloud", f"вход в CalDAV не удался: {hint}")]
    if s.calendar_name in names:
        return [Result(OK, "iCloud", f"вход ок, календарь «{s.calendar_name}» найден")]
    return [Result(OK, "iCloud", f"вход ок, календаря «{s.calendar_name}» нет — бот создаст его при первом «Принять»")]




async def check_itmo(s: Settings) -> list[Result]:
    if not (s.itmo_username and s.itmo_password):
        return [Result(SKIP, "my.itmo", "…")]
    with tempfile.TemporaryDirectory() as tmp:
        client = MyItmoClient(s.itmo_username, s.itmo_password, Path(tmp) / "itmo_tokens.json")
        try:
            today = datetime.now(ZoneInfo(s.tz)).date()
            days = await client.personal_schedule(today, today)
        except ItmoAuthError as exc:
            return [Result(FAIL, "my.itmo", str(exc))]
        except ItmoUnavailable as exc:
            return [Result(WARN, "my.itmo", f"…{exc})")]
    return [Result(OK, "my.itmo", f"…{len(days)}…")]




def _imap_login(host: str, user: str, password: str) -> None:
    conn = imaplib.IMAP4_SSL(host, timeout=20)
    try:
        conn.login(user, password)
        conn.select("INBOX", readonly=True)
    finally:
        try:
            conn.logout()
        except Exception:
            pass


async def check_mail(s: Settings) -> list[Result]:
    accounts = [a.strip() for a in s.mail_accounts.split(",") if a.strip()]
    passwords = [p.replace(" ", "") for p in s.mail_app_passwords.split(",")]
    if not accounts:
        return [Result(SKIP, "Почта", "…")]
    out = []
    for i, account in enumerate(accounts):
        password = passwords[i] if i < len(passwords) else ""
        if not password:
            out.append(Result(WARN, "Почта", f"{account}…"))
            continue
        try:
            await asyncio.to_thread(_imap_login, s.imap_host, account, password)
            out.append(Result(OK, "Почта", f"{account}…"))
        except Exception as exc:
            out.append(Result(FAIL, "Почта", f"{account}…{type(exc).__name__})"))
    return out




async def check_markets(s: Settings) -> list[Result]:
    from planner.features.markets import sources

    out = []
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "planner-bot/0.1 (personal)"}) as http:
        for name, call in (("…", sources.moex_index(http)), ("…", sources.cbr_rates(http, ["USD"])),
                           ("…", sources.crypto(http, ["bitcoin"]))):
            try:
                quotes = await call
                out.append(Result(OK if quotes else WARN, "Рынки", f"{name}: {'…' if quotes else '…'}"))
            except Exception as exc:
                out.append(Result(WARN, "Рынки", f"{name}…{type(exc).__name__})"))
    return out


CHECKS: list[Check] = [check_telegram, check_llm, check_icloud, check_itmo, check_mail, check_markets]


async def run_checks(settings: Settings, checks: list[Check] = CHECKS) -> list[Result]:
    results: list[Result] = []
    for check in checks:
        results += await check(settings)
    return results


def report(results: list[Result]) -> tuple[str, int]:
    lines = ["Проверка настройки", ""] + [f"{r.status} {r.area}: {r.text}" for r in results]
    fails = sum(r.status == FAIL for r in results)
    warns = sum(r.status == WARN for r in results)
    lines += ["", f"Итог: ошибок {fails}, предупреждений {warns}" + (" — можно запускать" if not fails else "")]
    return "\n".join(lines), 1 if fails else 0


def main() -> None:
    text, code = report(asyncio.run(run_checks(Settings())))
    print(text)
    sys.exit(code)


if __name__ == "__main__":
    main()
