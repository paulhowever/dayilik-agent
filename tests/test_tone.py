"""The bot's tone: a paragraph at the end of the model's prompt, nothing for «спокойный»."""

import pytest

from planner.packs import guest_setting_keys
from planner.services import assistant, rights
from planner.settings import default_of, validate_setting
from planner.text import tone
from tests.fakes import make_env


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock)


def test_calm_is_the_default_and_adds_nothing():
    assert default_of("tone") == tone.CALM and default_of("tone_swear") is False
    assert tone.prompt_part(tone.CALM, True) == ""
    assert tone.prompt_part("сломанное", True) == ""  # a broken value in his base is no tone, not a crash


@pytest.mark.parametrize(("said", "level"), [("Дерзкий", tone.BOLD), ("bold", tone.BOLD), (" свой ", tone.OWN),
                                              ("обычный", tone.CALM)])
def test_his_words_give_the_level(said, level):
    assert validate_setting("tone", said) == level


def test_an_unknown_word_is_refused():
    with pytest.raises(ValueError, match="спокойный, свой или дерзкий"):
        validate_setting("tone", "злой")


@pytest.mark.parametrize("level", [tone.OWN, tone.BOLD])
def test_each_level_has_its_own_paragraph_and_keeps_the_facts(level):
    part = tone.prompt_part(level)
    other = tone.OWN if level == tone.BOLD else tone.BOLD
    assert f"Тон: {level}." in part and f"Тон: {other}." not in part
    assert "факты, даты, числа и список дел не меняй" in part
    assert "Мат" not in part


def test_swearing_needs_the_switch():
    assert "Мат можно" in tone.prompt_part(tone.BOLD, True)
    assert "Мат" not in tone.prompt_part(tone.BOLD, "true")  # only the stored bool turns it on


async def test_the_calm_prompt_is_the_old_one_byte_for_byte(env):
    before = await assistant.system_prompt(env.ctx)
    await env.ctx.kv.set("tone", tone.CALM)
    await env.ctx.kv.set("tone_swear", True)
    assert await assistant.system_prompt(env.ctx) == before


async def test_the_assistant_prompt_ends_with_his_tone(env):
    await env.ctx.kv.set("tone", tone.BOLD)
    await env.ctx.kv.set("tone_swear", True)
    system = await assistant.system_prompt(env.ctx)
    assert system.endswith(tone.prompt_part(tone.BOLD, True))


def test_a_guest_and_the_chat_may_change_it():
    assert {"tone", "tone_swear"} <= set(guest_setting_keys())
    assert {"tone", "tone_swear"} <= set(rights.SETTINGS_ALLOWED)


def test_each_code_line_has_three_variants_and_calm_is_the_old_text():
    assert all(set(v) == set(tone.LEVELS) for v in tone.LINES.values())
    assert tone.line("undo_none", tone.CALM) == "Нечего откатывать."
    assert tone.line("evening_todo", "сломанное") == "Задачи на сегодня — отметь, что сделано:"


async def test_undo_with_nothing_to_undo_speaks_his_tone(env):
    from planner.services.replies import reply_to_card
    from tests.fakes import make_msg

    await env.ctx.kv.set("tone", tone.BOLD)
    await reply_to_card(env.ctx, 999, make_msg("отмена"))
    assert env.tg.sent[-1].text == tone.line("undo_none", tone.BOLD)
