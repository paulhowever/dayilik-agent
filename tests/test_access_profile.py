"""The bot's profile before /start: the code sets the description and the short
description at start, and only when Telegram has another text (no call when nothing changed)."""

from aiogram.methods import SetMyShortDescription
from aiogram.types import BotDescription, BotShortDescription

from planner.services import access as acc
from planner.tg import set_profile
from tests.tg_session import recording_bot


def test_the_profile_says_what_to_do_and_that_entry_is_by_request():
    assert acc.PROFILE == ("Кидай сюда дела как в „Избранное“ — разложу по дням и напомню вовремя.\n"
                           "Вход по заявке.")
    assert len(acc.PROFILE) <= 512 and len(acc.PROFILE_SHORT) <= 120  # Telegram's limits
    assert "{owner}" not in acc.PROFILE + acc.PROFILE_SHORT  # one text for everyone, before anyone is known


async def test_a_new_profile_text_is_set():
    bot, session = recording_bot()
    session.responses["GetMyDescription"] = BotDescription(description="старое")
    session.responses["GetMyShortDescription"] = BotShortDescription(short_description="старое")
    assert await set_profile(bot, acc.PROFILE, acc.PROFILE_SHORT) == ["description", "short_description"]
    (desc,) = session.named("SetMyDescription")
    (short,) = session.named("SetMyShortDescription")
    assert desc.description == acc.PROFILE and short.short_description == acc.PROFILE_SHORT


async def test_the_same_profile_text_is_not_set_again():
    bot, session = recording_bot()
    session.responses["GetMyDescription"] = BotDescription(description=acc.PROFILE)
    session.responses["GetMyShortDescription"] = BotShortDescription(short_description=acc.PROFILE_SHORT)
    assert await set_profile(bot, acc.PROFILE, acc.PROFILE_SHORT) == []
    assert session.named("SetMyDescription", "SetMyShortDescription") == []


async def test_the_old_short_text_is_cleared_once_and_nothing_else_is_written():
    """No «Описание» line on the profile page at all."""
    bot, session = recording_bot()
    session.responses["GetMyDescription"] = BotDescription(description=acc.PROFILE)
    session.responses["GetMyShortDescription"] = BotShortDescription(short_description="старое")
    assert await set_profile(bot, acc.PROFILE, acc.PROFILE_SHORT) == ["short_description"]
    (short,) = session.named("SetMyShortDescription")
    assert isinstance(short, SetMyShortDescription) and short.short_description == ""
    assert session.named("SetMyDescription") == []


async def test_an_empty_short_text_on_telegram_is_not_written_again():
    bot, session = recording_bot()
    session.responses["GetMyDescription"] = BotDescription(description=acc.PROFILE)
    session.responses["GetMyShortDescription"] = BotShortDescription(short_description="")
    assert await set_profile(bot, acc.PROFILE, acc.PROFILE_SHORT) == []
    assert session.named("SetMyShortDescription") == []


def test_the_bot_sets_its_profile_at_start():
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "planner/app.py").read_text(encoding="utf-8")
    assert "set_profile(bot, PROFILE, PROFILE_SHORT)" in source
