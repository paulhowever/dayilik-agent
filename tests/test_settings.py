"""/settings: every key has its own rule, nothing can switch off «only the bot topic», a bare key only shows."""

import pytest

from planner.bot.handlers_core import settings_answer
from planner.bot.quiet import QuietTopics
from planner.settings import DEFAULT_SETTINGS, INTERNAL_SETTINGS, validate_setting
from tests.fakes import make_env

PUBLIC = [k for k in DEFAULT_SETTINGS if k not in INTERNAL_SETTINGS]


@pytest.fixture(autouse=True, scope="module")
def feature_settings():
    """The keys of the features are registered when a context is built; this file must not lean on other tests
    having built one."""
    from planner.features import load_features
    from planner.settings import register

    for feature in load_features():
        register(*feature.settings())


@pytest.fixture
async def env(db, clock):
    e = await make_env(db, clock)
    await e.ctx.topics.upsert(90, "бот")
    return e


@pytest.mark.parametrize("key", PUBLIC)
def test_every_default_passes_its_own_rule(key):
    validate_setting(key, DEFAULT_SETTINGS[key])  # no key falls through unchecked


@pytest.mark.parametrize("key", sorted(INTERNAL_SETTINGS))
def test_internal_keys_are_not_editable(key):
    with pytest.raises(ValueError):
        validate_setting(key, "1")


@pytest.mark.parametrize(("raw", "expected"), [
    ("summary,itmo,gym", ["itmo", "summary", "docs", "fam", "gym", "it", "me", "work"]),
    ("me rhythm", ["itmo", "summary", "docs", "fam", "gym", "it", "me", "work", "rhythm"]),
    ([], ["itmo", "summary", "docs", "fam", "gym", "it", "me", "work"]),  # never opens the plan, docs, unread
])
def test_quiet_topics_are_roles_and_always_keep_the_plan_topics(raw, expected):
    assert validate_setting("quiet_topics", raw) == expected


@pytest.mark.parametrize(("key", "bad"), [
    ("quiet_topics", "summary,nonsense"),
    ("bot_topic", "summary"),
    ("classes", [{"key": "eng", "title": "англ", "day": "monday", "start": "10:00", "end": "11:30"}]),
    ("classes", "eng"),
    ("sport_teams", ["Севилья:x"]),
    ("training_time", "sun 19:00"),
    ("ping_stickers", "not a pack!"),
])
def test_garbage_is_refused(key, bad):
    with pytest.raises(ValueError):
        validate_setting(key, bad)


@pytest.mark.parametrize("bad", ["22:00-22:00", "8:00-08:00", "00:00-00:00"])
def test_quiet_hours_with_one_start_and_end_are_refused(bad):
    """Equal bounds would mean no quiet hours at all, so a slip of the finger must not switch the
    night's silence off. The same time in two spellings («8:00» and «08:00») is still one time."""
    with pytest.raises(ValueError, match="совпадают"):
        validate_setting("quiet_hours", bad)


@pytest.mark.parametrize("good", ["23:30-08:00", "22:00-22:01", "7:00-9:00"])
def test_quiet_hours_with_two_bounds_are_kept(good):
    assert validate_setting("quiet_hours", good) == good


@pytest.mark.parametrize("role", ["docs", "reminds", "yt"])
def test_the_bot_topic_is_never_a_topic_the_bot_does_not_touch(role):
    with pytest.raises(ValueError):
        validate_setting("bot_topic", role)


async def test_a_stored_docs_bot_topic_never_sends_the_quiet_ones_into_docs(env):
    await env.ctx.kv.set("bot_topic", "docs")  # saved before the rule refused it
    assert await QuietTopics(env.ctx).target(10) == (True, 90)
    await env.ctx.kv.set("quiet_topics", ["me"])  # an old list without docs: docs stays quiet anyway
    assert (await QuietTopics(env.ctx).target(30))[0] is True


async def test_a_bare_key_shows_and_saves_nothing(env):
    before = await env.ctx.kv.get("quiet_topics")
    answer = await settings_answer(env.ctx, "quiet_topics")
    assert "по умолчанию" in answer and await env.ctx.kv.get("quiet_topics") == before


async def test_a_broken_stored_value_still_keeps_summary_quiet(env):
    await env.ctx.kv.set("quiet_topics", "summary,itmo")  # a string, as the old /settings used to save it
    assert await QuietTopics(env.ctx).target(10) == (True, 90)
    await env.ctx.kv.set("quiet_topics", [])
    assert await QuietTopics(env.ctx).target(20) == (True, 90)


async def test_off_clears_a_list_setting(env):
    assert "gym_days = []" in await settings_answer(env.ctx, "gym_days off")


@pytest.mark.parametrize("args", ["push_limit = 9", "push_limit=9", "push_limit =9", "push_limit= 9"])
async def test_a_key_written_as_the_listing_shows_it_is_saved(env, args):
    # the listing reads «push_limit = 6», so the owner writes it back that way
    assert "push_limit = 9" in await settings_answer(env.ctx, args)
    assert await env.ctx.kv.get("push_limit") == 9


# --- the registry ------------------------------------------------------------------------------------


def test_every_job_schedule_setting_has_the_schedule_rule():
    from planner.features import load_features
    from planner.scheduler import CORE_JOBS

    jobs = list(CORE_JOBS) + [j for f in load_features() for j in f.jobs()]
    for job in jobs:
        if job.schedule_setting:
            assert validate_setting(job.schedule_setting, "mon 09:00") == "mon 09:00", job.id
            with pytest.raises(ValueError):
                validate_setting(job.schedule_setting, "someday")


async def test_defaults_are_copies_and_unknown_keys_only_warn(env, caplog):
    offsets = await env.ctx.kv.get("deadline_offsets")
    offsets.append(99)
    assert await env.ctx.kv.get("deadline_offsets") == DEFAULT_SETTINGS["deadline_offsets"]
    assert await env.ctx.kv.get("no_such_key") is None
    assert "not registered" in caplog.text
    caplog.clear()
    assert await env.ctx.kv.get("state:anything") is None and "not registered" not in caplog.text


async def test_settings_lists_only_editable_keys(env):
    await env.ctx.kv.set("state:praise_last", {"msg_id": 1})
    listing = await settings_answer(env.ctx, "")
    assert "quiet_topics" in listing and "state:" not in listing and "watch_sheets" not in listing


async def test_a_feature_registers_its_own_setting(db, clock):
    from planner.features.base import Feature
    from planner.settings import REGISTRY, SettingSpec

    class WithSetting(Feature):
        name = "with_setting"

        def settings(self):
            return [SettingSpec("test_feature_flag", True, lambda v: bool(v), doc="тест")]

    try:
        env = await make_env(db, clock, features=[WithSetting()])
        assert await env.ctx.kv.get("test_feature_flag") is True
        assert "тест" in await settings_answer(env.ctx, "test_feature_flag")
    finally:
        REGISTRY.pop("test_feature_flag", None)
        DEFAULT_SETTINGS.pop("test_feature_flag", None)


async def test_bookkeeping_keys_move_under_state(tmp_path):
    import sqlite3

    from planner.db import Database

    path = tmp_path / "live.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.executemany("INSERT INTO settings VALUES (?, ?)",
                         [("praise_last", '{"msg_id": 5}'), ("job_fail:core.sheets", '"2026-10-30"'),
                          ("push_limit", "4")])
    db = Database(str(path))
    await db.connect()
    keys = {r[0] for r in await db.fetchall("SELECT key FROM settings")}
    assert keys == {"state:praise_last", "state:job_fail:core.sheets", "push_limit"}
    await db.close()


# --- features own their keys -----------------------------------------------------------------------------

def _feature_specs():
    from planner.features import load_features

    return [(f.name, spec) for f in load_features() for spec in f.settings()]


@pytest.mark.parametrize(("feature", "spec"), _feature_specs(), ids=lambda v: getattr(v, "key", v))
def test_every_feature_setting_has_a_doc_and_a_rule(feature, spec):
    from planner.settings import REGISTRY, register

    register(spec)
    assert spec.doc, f"{feature}.{spec.key} has no doc"
    registered = REGISTRY[spec.key]
    assert registered.doc == spec.doc and (registered.parse is not None or not registered.editable)
    if registered.editable:
        validate_setting(spec.key, registered.default)


async def test_a_missing_feature_leaves_its_keys_checked_by_the_core(db, clock):
    from planner.settings import FALLBACK

    env = await make_env(db, clock, features=[])  # no markets, no sport
    assert FALLBACK["market_alert_pct"].parse("7") == 7.0
    with pytest.raises(ValueError):
        FALLBACK["sport_days"].parse("99")
    assert await env.ctx.kv.get("sport_days") == 14
    assert await settings_answer(env.ctx, "market_alert_pct 7") == "market_alert_pct = 7.0"


def test_a_feature_cannot_change_a_core_default():
    from planner.settings import SettingSpec, register

    with pytest.raises(ValueError):
        register(SettingSpec("sport_days", 99, doc="другой дефолт"))


# --- only ASCII digits make a time; a name keeps no control or format characters ---

@pytest.mark.parametrize("raw", ["٠٩:٠٠", "09:٣٠", "٩:00", "０９:００"])
def test_a_time_of_other_digits_is_refused_not_stored_half_converted(raw):
    from planner.text.guest_settings import time_of_day

    assert time_of_day(raw) is None
    for key in ("morning_time", "training_time"):  # a schedule and a plain time of day
        with pytest.raises(ValueError):
            validate_setting(key, raw)


@pytest.mark.parametrize(("raw", "name"), [
    ("Аня\x00", "Аня"), ("‮Аня", "Аня"), ("Ан​я", "Аня"), ("\x07Лис⁦", "Лис"), ("​", ""),
])
def test_a_name_loses_its_control_and_format_characters(raw, name):
    assert validate_setting("call_name", raw) == name
