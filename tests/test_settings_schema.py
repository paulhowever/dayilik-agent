"""Form meta of the settings registry."""

import pytest

from planner import settings as st
from planner.features.base import Feature
from planner.settings import REGISTRY, SettingSpec, editable_keys, kind_of, validate_setting

KINDS = {"flag", "time", "schedule", "hours", "int", "days", "list", "text", "json", "rows", "weekdays"}
TIME_KEYS = ["morning_time", "deadlines_time", "evening_time", "weekly_time", "monthly_time", "quiet_hours",
             "push_limit", "deadline_offsets", "hints", "morning_sticker", "praise_sticker", "important_offsets",
             "important_kinds", "call_name",
             "phrase_on", "phrase_themes", "bot_pins", "plan_pin_days",
             "tone", "tone_swear"]


@pytest.fixture(autouse=True, scope="module")
def feature_settings():
    """The keys of the features (study_hide, dividends) are registered when a context is built; this file must not
    lean on other tests having built one."""
    from planner.features import load_features

    for feature in load_features():
        st.register(*feature.settings(), group=feature.title)


def test_every_editable_key_has_one_of_nine_kinds():
    assert {k: kind_of(REGISTRY[k]) for k in editable_keys() if kind_of(REGISTRY[k]) not in KINDS} == {}


@pytest.mark.parametrize("key, kind", [
    ("morning_time", "time"), ("weekly_time", "schedule"), ("mail_time", "schedule"), ("quiet_hours", "hours"),
    ("push_limit", "int"), ("deadline_offsets", "days"), ("mail_watch", "flag"),
    ("owner_name", "text"), ("classes", "json"), ("training_time", "time"),
])
def test_kind_by_default_and_rule(key, kind):
    assert kind_of(REGISTRY[key]) == kind


@pytest.mark.parametrize("key", TIME_KEYS)
def test_time_screen_keys_have_screen_and_russian_title(key):
    spec = REGISTRY.get(key) or pytest.skip("its feature is not in this copy")
    assert spec.screen == "time"
    assert spec.title != key and any("а" <= c.lower() <= "я" for c in spec.title)


def test_title_defaults_to_first_part_of_doc_else_key():
    assert SettingSpec("x", 1, doc="твои команды: Севилья:102").title == "твои команды"
    assert SettingSpec("x", 1, doc="обновление матчей, ЧЧ:ММ").title == "обновление матчей, ЧЧ:ММ"
    assert SettingSpec("x", 1).title == "x"
    assert SettingSpec("x", 1, title="Утро", doc="что-то").title == "Утро"


def test_feature_title_defaults_to_name():
    class F(Feature):
        name = "abc"

    class G(Feature):
        name = "abc"
        title = "Абв"

    assert F().title == "abc"
    assert G().title == "Абв"


CORE_ONLY = ("max_users", "owner_name", "plan_source", "asks_capture", "bot_topic", "busy_calendar", "class_links",
             "history_daily_tokens", "guest_monthly_tokens", "history_topics", "lab_day",
             "ping_stickers", "quiet_topics", "training_time", "vault_daily_tokens")


@pytest.mark.parametrize("key", CORE_ONLY)
def test_a_core_key_without_a_feature_has_a_russian_title_and_a_hint(key):
    spec = REGISTRY[key]
    assert spec.title != key and any("а" <= c.lower() <= "я" for c in spec.title), spec.title
    assert spec.doc


def test_the_titles_the_mockups_name():
    assert {k: REGISTRY[k].title for k in ("max_users", "quiet_topics", "owner_name", "plan_source")} == {
        "max_users": "Мест в боте", "quiet_topics": "Тихие топики", "owner_name": "Имя владельца в текстах",
        "plan_source": "Где план"}


@pytest.mark.parametrize("key", ["market_alert_pct", "market_alert_crypto_pct"])
def test_an_alert_threshold_is_text_because_it_takes_fractions(key):
    assert kind_of(REGISTRY[key]) == "text"
    assert validate_setting(key, "2,5") == 2.5


def test_every_key_has_one_of_the_nine_kinds():
    from planner.settings import KINDS

    assert {kind_of(REGISTRY[k]) for k in editable_keys()} <= set(KINDS)


# --- rows, weekdays and the screens ------------------------------------------------------------------------------

ROWS = {"class_links": "link", "sport_teams": "team", "myitmo_hide": "text", "study_hide": "text",
        "market_crypto": "text", "market_currencies": "text", "market_shares": "text", "history_topics": "text",
        "quiet_topics": "text"}


@pytest.mark.parametrize("key, row", sorted(ROWS.items()))
def test_a_list_of_records_is_rows_with_its_row_format(key, row):
    assert kind_of(REGISTRY[key]) == "rows"
    assert REGISTRY[key].row == row


def test_gym_days_are_weekday_chips():
    assert kind_of(REGISTRY["gym_days"]) == "weekdays"


def test_only_rows_have_a_row_format():
    assert {k for k in editable_keys() if REGISTRY[k].row} == {k for k in editable_keys()
                                                               if kind_of(REGISTRY[k]) == "rows"}
    assert {REGISTRY[k].row for k in editable_keys() if REGISTRY[k].row} <= {"text", "link", "team"}


def test_a_team_row_is_a_name_or_name_colon_id():
    assert validate_setting("sport_teams", [{"name": "Севилья", "id": 102}, "Арсенал: 101", "Спартак"]) == [
        {"name": "Севилья", "id": 102}, {"name": "Арсенал", "id": 101}, {"name": "Спартак"}]
    with pytest.raises(ValueError, match="Арсенал:101"):
        validate_setting("sport_teams", ["Арсенал:x"])


def test_gym_days_keep_their_form():
    assert validate_setting("gym_days", ["mon", "wed"]) == ["mon", "wed"]


def test_every_list_key_keeps_its_items_when_sent_back_as_a_list():
    """The page sends a list as a list: stored value → validate_setting → the same items, whatever the key's own
    way to split a string (myitmo_hide on «;»)."""
    for key in editable_keys():
        if kind_of(REGISTRY[key]) not in ("list", "rows") or REGISTRY[key].row not in ("", "text"):
            continue
        stored = validate_setting(key, REGISTRY[key].default)
        assert validate_setting(key, list(stored)) == stored, key
    hide = ["чт python лаба", "физкультура"]
    assert validate_setting("myitmo_hide", hide) == hide


# --- «Все настройки» reads in Russian ----------------------------------------------------------------------------

LATIN_DAY = r"\b(mon|tue|wed|thu|fri|sat|sun)\b"


def test_every_title_is_a_short_label_and_not_the_hint():
    import re

    bad = {k: s.title for k in editable_keys() if (s := REGISTRY[k]) and (
        len(s.title) > 38 or s.title == k or not s.title[0].isupper() or "например" in s.title
        or re.search(LATIN_DAY, s.title) or re.search("[A-Z]{2}:|ГГГГ", s.title))}
    assert bad == {}


def test_a_title_changes_no_default_and_no_rule():
    assert REGISTRY["mail_time"].default == "mon,thu 10:30"
    assert validate_setting("mail_time", "Fri 09:00") == "fri 09:00"
    assert REGISTRY["itmo_day"].default is None and validate_setting("itmo_day", "вт") == "tue"


# --- the field's kind by what the key holds (planner/webapp/schema.py) ------------------------------------------------


@pytest.mark.parametrize("values, kind", [
    ({"lab_day": "tue"}, "weekday"), ({"lab_day": None}, "weekday"), ({"itmo_day": "вт"}, "weekday"),
    # any text key: a feature's own one may hold a day and a time
    ({"owner_name": "sun 12:00"}, "schedule"), ({"owner_name": ""}, "text"), ({"owner_name": "12:00"}, "text"),
    ({"owner_name": "sun 12:00 x"}, "text"),
    ({"morning_time": "sun 21:00"}, "text"),  # a time key kept in another form stays a text field
])
def test_the_form_draws_a_day_as_a_day_and_a_schedule_as_one(values, kind):
    from planner.webapp.schema import fields_of

    assert [f["kind"] for f in fields_of(values)] == [kind]
