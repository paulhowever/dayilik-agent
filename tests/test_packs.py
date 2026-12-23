"""Packs: an instance has the features of its packs (all by default), a guest the
checked features of every pack but the owner's personal one."""

from __future__ import annotations

import logging

from planner.config import Settings
from planner.features import FEATURE_NAMES, load_features
from planner.packs import GUEST_PACKS, PACKS, guest_jobs, instance_feature_names


def _settings(**kw) -> Settings:
    return Settings(_env_file=None, owner_id=1, bot_token="x", **kw)


def test_every_feature_is_in_exactly_one_pack():
    names = [f for p in PACKS for f in p.features]
    assert sorted(names) == sorted(FEATURE_NAMES)


def test_no_packs_named_means_all_of_them_in_the_old_order():
    assert instance_feature_names(_settings()) == FEATURE_NAMES


def test_named_packs_come_with_the_core():
    names = instance_feature_names(_settings(packs="itmo, sport"))
    assert set(names) == {"praise", "media", "proactive", "board", "phrase", "mycal", "forum", "myitmo", "signup",
                          "homework", "group", "study", "schedule", "sport"}
    assert list(names) == [n for n in FEATURE_NAMES if n in names]


def test_an_unknown_pack_is_skipped_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING):
        names = instance_feature_names(_settings(packs="itmo,chess"))
    assert "chess" in caplog.text and "study" in names


def test_the_personal_pack_is_never_a_guest_s():
    personal = [p.name for p in PACKS if p.personal]
    assert personal == ["owner"] and "owner" not in GUEST_PACKS
    assert not any(p.guest_ready for p in PACKS if p.personal)


def test_a_shared_job_is_never_a_guest_s_whatever_his_packs_list():
    """JobSpec.shared runs once per process on the instance's context: a pack listing it changes nothing."""
    from planner.features.base import Feature, JobSpec

    async def run(ctx):
        return None

    class Polls(Feature):
        name = "proactive"

        def jobs(self):
            return [JobSpec("proactive.morning", run, schedule="08:00", shared=True),
                    JobSpec("proactive.deadlines", run, schedule="09:00")]

    assert {j.id for j in guest_jobs([Polls()])} >= {"proactive.deadlines"}
    assert "proactive.morning" not in {j.id for j in guest_jobs([Polls()])}


# --- the owner's values live in his pack; everyone else starts from neutral ones ---


async def _instance(db, clock, tmp_path, **kw):
    from planner.context import build_context
    from tests.fakes import CHAT, OWNER, FakeMessenger, ScriptedLLM

    settings = Settings(_env_file=None, owner_id=OWNER, planner_chat_id=CHAT, bot_token="x", data_dir=str(tmp_path),
                        **kw)
    return await build_context(settings, tg=FakeMessenger(), llm=ScriptedLLM(db, clock), calendar_port=None,
                               clock=clock, db=db)


def test_a_copy_without_the_owner_s_file_has_no_seed(monkeypatch):
    from planner import packs

    def missing(name):
        raise ModuleNotFoundError(name=name)

    monkeypatch.setattr(packs.importlib, "import_module", missing)
    assert packs.owner_seed() == {}


def test_an_unknown_pack_is_told_once(caplog):
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            instance_feature_names(_settings(packs="itmo,tennis"))
    assert caplog.text.count("tennis") == 1


# --- a pack describes its guest's settings and its Mini App screen ---

def test_a_guest_s_setting_keys_are_the_packs_in_their_order():
    from planner.packs import guest_setting_keys

    assert guest_setting_keys() == ["morning_time", "deadlines_time", "monthly_time", "quiet_hours", "hints",
                                    "morning_sticker",
                                    "praise_sticker",
                                    "important_offsets", "important_kinds",
                                    "call_name",
                                    "phrase_on", "phrase_themes",
                                    "bot_pins", "plan_pin_days",
                                    "tone", "tone_swear",
                                    "study_hide", "classes",
                                    "sport", "sport_ucl", "sport_teams",  # football, per person
                                    "markets_on", "market_morning", "market_crypto", "market_currencies",
                                    "market_shares", "market_alert_pct", "market_alert_crypto_pct"]
    assert not any(p.guest_settings for p in PACKS if p.personal)


def test_every_guest_setting_has_his_words():
    from planner.packs import guest_setting_keys
    from planner.text import guest_settings

    keys = guest_setting_keys()
    assert not [k for k in keys if k not in guest_settings.DOCS]
    assert not [k for k in guest_settings.DOCS if k not in keys]  # no words for a key no pack gives him


# A key of a feature may sit on another screen than its pack's: key → why
SCREEN_EXCEPTIONS = {
    "gym_days": "the gym is declared by the owner's links feature but is the sport screen's (his own, no guest has it)",
    "gym_goal_date": "same: the gym's goal date is declared by links, shown on the sport screen",
}


def test_a_feature_key_is_on_its_pack_s_screen_or_on_none():
    from planner.settings import REGISTRY, register

    packs_of = {f: p for p in PACKS for f in p.features}
    for feature in load_features():
        register(*feature.settings(), group=feature.title)
        pack = packs_of[feature.name]
        for spec in feature.settings():
            screen = REGISTRY[spec.key].screen
            if spec.key in SCREEN_EXCEPTIONS:
                continue
            assert screen in ("", pack.screen), f"{spec.key}: screen {screen!r}, pack {pack.name} has {pack.screen!r}"
