"""Who may change which setting (services/rights): the table is what /settings and the chat allow,
key by key — a person keeps exactly his keys, the owner keeps every editable one, and no
person changes an owner-only key (max_users)."""

from __future__ import annotations

import pytest

from planner.bot.handlers_core import guest_settings_answer, settings_answer
from planner.services import chat_actions, rights
from planner.services.chat_actions import Proposed
from planner.settings import REGISTRY, editable_keys
from tests.fakes import make_env
from tests.test_tenants import tenant_of

# the money pack's keys of a guest
MONEY = ("markets_on", "market_morning", "market_crypto", "market_currencies", "market_shares", "market_alert_pct",
         "market_alert_crypto_pct")
# his /settings (+ study_hide once he joined the study; + classes, filled from his files)
# + hints: feature discovery
# + morning_sticker: the morning sticker as his own option
# + important_offsets, important_kinds: the importance level's days and kinds
# + call_name: the name in his morning's first line, his to change
# + praise_sticker: a sticker for a closed deed, his own option
# + phrase_on, phrase_themes: the daily phrase, his own
# + sport, sport_ucl, sport_teams: his own football, off by default
# + bot_pins, plan_pin_days: his plan message's pin and window
SPORT = ("sport", "sport_ucl", "sport_teams")
PERSON_SETTINGS_KEYS = {"morning_time", "deadlines_time", "monthly_time", "quiet_hours", "hints", "morning_sticker",
                        "praise_sticker",
                        "important_offsets", "important_kinds", "call_name", "phrase_on", "phrase_themes",
                        "bot_pins", "plan_pin_days", "tone", "tone_swear", "study_hide", "classes", *SPORT, *MONEY}
PERSON_CHAT = ("morning_time", "quiet_hours", "call_name", "tone", "tone_swear", "sport", "sport_ucl", "markets_on",
               "market_morning",
               "market_alert_pct", "market_alert_crypto_pct")


@pytest.fixture(autouse=True, scope="module")
def feature_settings():
    from planner.features import load_features
    from planner.settings import register

    for feature in load_features():
        register(*feature.settings())


@pytest.fixture
async def owner(db, clock):
    return (await make_env(db, clock)).ctx


@pytest.fixture
async def guest(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    yield t
    await t.db.close()


async def test_the_owner_edits_every_editable_key_of_the_registry(owner):
    assert {k for k in REGISTRY if rights.can_edit(owner, k)} == set(editable_keys())
    assert set(rights.visible_keys(owner)) == set(editable_keys())


async def test_a_person_s_own_word_is_not_in_the_owner_s_chat(owner):
    """«зови меня …» is another person's word; the owner's list is his prompt as it is, and a key the model
    names past it gets no «Да»."""
    assert "call_name" in rights.PERSON_ONLY and "call_name" not in chat_actions.prompt_part()
    prep = await chat_actions.prepare(owner, Proposed("setting", "call_name Аня"), "зови меня Аня")
    assert (prep.text, prep.proposed) == (chat_actions.NOT_OFFERED, None)


@pytest.mark.parametrize("key", sorted(k for k in REGISTRY if k not in PERSON_SETTINGS_KEYS))
async def test_a_person_changes_no_owner_only_key(guest, key):
    before = await guest.kv.get(key)
    answer = await guest_settings_answer(guest, f"{key} 7")
    assert "Твои настройки" in answer and await guest.kv.get(key) == before
    assert not rights.can_edit(guest, key) and not rights.can_edit(guest, key, chat=True)


async def test_a_person_does_not_change_max_users(guest):
    before = await guest.kv.get("max_users")
    await guest_settings_answer(guest, "max_users 20")
    assert await guest.kv.get("max_users") == before
    assert not rights.can_edit(guest, "max_users") and not rights.can_edit(guest, "max_users", chat=True)
    assert not chat_actions.offered(Proposed("setting", "max_users 20"))


async def test_the_owner_changes_max_users(owner):
    assert "max_users = 7" in await settings_answer(owner, "max_users 7")
    assert await owner.kv.get("max_users") == 7


async def test_a_person_changes_his_own_keys(guest):
    assert "08:45" in await guest_settings_answer(guest, "morning_time 8:45")
    assert await guest.kv.get("morning_time") == "08:45"


async def test_a_person_names_himself_in_his_own_words_and_off_is_no_name(guest):
    """call_name is his key — any one line up to 30 signs, said back escaped; «off» and blank are no name."""
    assert "call_name = без имени — как тебя звать в первой строке утра" in await guest_settings_answer(guest, "")
    assert await guest_settings_answer(guest, "call_name  Анна   Мария ") == "Зову тебя теперь Анна Мария."
    assert await guest.kv.get("call_name") == "Анна Мария"
    assert await guest_settings_answer(guest, "call_name Анна Мария") == "Зову тебя и так Анна Мария."
    assert await guest_settings_answer(guest, "call_name <b>Аня") == "Зову тебя теперь &lt;b&gt;Аня."
    assert await guest_settings_answer(guest, "call_name " + "я" * 31) == (
        "Не сохранил: имя до 30 символов; off — без имени.")
    assert await guest.kv.get("call_name") == "<b>Аня"
    assert await guest_settings_answer(guest, "call_name off") == "Зову тебя теперь без имени."
    assert await guest.kv.get("call_name") == ""
    assert "call_name = без имени — " in await guest_settings_answer(guest, "call_name")


async def test_a_person_hides_a_word_in_his_own_words(guest):
    """His /settings lists study_hide once he joined the group's study, keeps it a list (as /hide
    does) and says it his way."""
    assert "study_hide" not in await guest_settings_answer(guest, "")  # «Нет» to study: not a word about it
    await guest.kv.set("study_group", True)
    assert "study_hide" in await guest_settings_answer(guest, "")
    answer = await guest_settings_answer(guest, "study_hide английский физра")
    assert await guest.kv.get("study_hide") == ["английский", "физра"]
    assert "английский, физра" in answer and "[" not in answer
    assert "английский, физра" in await guest_settings_answer(guest, "study_hide")
    await guest_settings_answer(guest, "study_hide off")
    assert await guest.kv.get("study_hide") == []


def test_a_person_s_keys_come_from_the_packs_in_the_old_order(guest):
    assert rights.visible_keys(guest) == ["morning_time", "deadlines_time", "monthly_time", "quiet_hours", "hints",
                                          "morning_sticker", "praise_sticker", "important_offsets",
                                          "important_kinds", "call_name", "phrase_on", "phrase_themes",
                                          "bot_pins", "plan_pin_days", "tone", "tone_swear", "study_hide", "classes",
                                          *SPORT, *MONEY]
    assert rights.visible_keys(guest, chat=True) == list(PERSON_CHAT)
    assert rights.PERSON_CHAT == PERSON_CHAT


def test_rights_has_no_literal_list_of_a_guest_s_keys():
    import inspect

    src = inspect.getsource(rights)
    assert '"deadlines_time"' not in src and '"study_hide"' not in src
