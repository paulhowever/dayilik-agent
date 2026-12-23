"""/help is a map on one screen with «daylik» and «Все команды»;
«Все команды» edits the same message into the full map as it was before; the «/» menu is four lines for a guest and
six for the owner."""

from __future__ import annotations

from html import escape
from types import SimpleNamespace

import pytest

from planner.bot import handlers_core
from planner.bot.handlers_core import CORE_HELP, calendar_help
from planner.webapp.menu import GUEST_COMMANDS, MENU, OWNER_COMMANDS, MenuButtons, _menu_job
from planner.features import load_features
from planner.features.proactive import ProactiveFeature
from tests.fakes import OWNER, installed, live_env, telegram_error
from tests.integration.conftest import make_live  # noqa: F401 - the fixture
from tests.test_access import UID, make_access, press_under, say, started, stopped, to

SIX = ["day", "dd", "pairs", *installed("markets"), "undo", "help"]  # the owner's


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await started(await live_env(db, clock, features=[ProactiveFeature()], data_dir=str(tmp_path)))
    await make_access(e, tmp_path)  # the guest packs of prod
    yield e
    await stopped(e)


def app_at(monkeypatch, url):
    async def current(_settings, transport=None):
        return url

    monkeypatch.setattr(handlers_core, "current_url", current)


def last(e, chat):
    return to(e, chat)[-1]


def labels(sent):
    markup = sent.reply_markup
    return [b.text for row in (markup.inline_keyboard if markup else []) for b in row]


def all_commands(sent):
    return next(b.callback_data for row in sent.reply_markup.inline_keyboard for b in row
                if b.text == handlers_core.ALL_COMMANDS)


async def test_the_owners_help_is_six_commands_and_all_commands_gives_his_full_list(env, monkeypatch):
    app_at(monkeypatch, None)
    await say(env, OWNER, "/help")
    sent = last(env, OWNER)
    lines, untried = sent.text.split("\n\n")
    assert [ln.split()[0] for ln in lines.splitlines()] == [f"/{c}" for c in SIX] + ["/dd"]  # «/dd важное»
    assert untried == "Ещё не пробовал:\n• «напомни в 18:00 …» — пинг ровно в срок"  # his own records only
    assert labels(sent) == ["Все команды"]
    full = [*CORE_HELP, *(line for f in env.ctx.features for line in f.help()), *await calendar_help(env.ctx)]
    edit = await press_under(env, OWNER, sent, all_commands(sent))
    assert edit.text == "\n".join(escape(line) for line in full)
    assert [ln for ln in edit.text.splitlines() if ln.startswith("/week ")] == ["/week — неделя вперёд"]


# --- the «/» menu ---

class FakeTg:
    def __init__(self, fail: set[int] | None = None) -> None:
        self.commands: dict[int, list[tuple[str, str]]] = {}
        self.fail = fail or set()

    async def set_commands(self, commands, *, chat_id):
        if chat_id in self.fail:
            raise RuntimeError("Forbidden: bot was blocked by the user")
        self.commands[chat_id] = list(commands)


def test_the_menus_are_four_lines_for_a_guest_and_six_for_the_owner():
    assert GUEST_COMMANDS == [("day", "сегодня и завтра"), ("week", "неделя вперёд"),
                              ("undo", "отменить последнее"), ("help", "что я умею")]
    assert [c for c, _ in OWNER_COMMANDS] == SIX


async def test_the_menu_job_sets_each_persons_menu_once_even_without_an_app():
    users = {UID: SimpleNamespace(status="approved", consent_at="2026-11-01")}
    tg = FakeTg()

    async def setup_line(_uid):  # his setup is over: no welcome with «Настроить утро» to move
        return None

    access = SimpleNamespace(users=users, loaded=True, setup_line=setup_line)
    ctx = SimpleNamespace(owner=SimpleNamespace(id=OWNER), access=access, tg=tg,
                          settings=SimpleNamespace(webapp_port=0, webapp_url="", webapp_tunnel=""),
                          extras={MENU: MenuButtons(SimpleNamespace())})
    await _menu_job(ctx)
    assert tg.commands == {OWNER: OWNER_COMMANDS, UID: GUEST_COMMANDS}
    tg.commands.clear()
    await _menu_job(ctx)
    assert tg.commands == {}  # once per person: a restart sets them again


async def test_a_failed_menu_is_tried_again_on_the_next_run():
    menu = MenuButtons(SimpleNamespace())
    tg = FakeTg(fail={UID})
    await menu.sync_commands(tg, OWNER, [OWNER, UID])
    assert list(tg.commands) == [OWNER]
    tg.fail = set()
    await menu.sync_commands(tg, OWNER, [OWNER, UID])
    assert list(tg.commands) == [OWNER, UID]


# --- the owner's full list with every feature, a second press ---

async def test_the_owners_full_list_with_every_feature_fits_telegram_and_loses_no_line(make_live):  # noqa: F811
    live = await make_live(features=load_features())
    await live.say("/help")
    mark = live.api.mark()
    await live.press_label("Все команды")
    shown = [m.text for m in live.api.edits(since=mark)] + live.api.texts(since=mark)
    assert all(len(t.encode("utf-16-le")) // 2 <= 4096 for t in shown), [len(t) for t in shown]
    assert "\n".join(shown) == await handlers_core.full_help(live.ctx)  # whole lines, nothing dropped


async def test_a_second_press_of_all_commands_is_no_error_for_the_owner(env, monkeypatch):
    app_at(monkeypatch, None)
    await say(env, OWNER, "/help")
    sent = last(env, OWNER)
    before = len(env.session.sends())
    env.session.fail_next("EditMessageText", telegram_error(
        "bad_request", "Bad Request: message is not modified: specified new message content and reply markup are "
        "exactly the same as a current content and reply markup of the message"))
    await press_under(env, OWNER, sent, all_commands(sent))
    assert env.session.sends()[before:] == []  # no line about a failed handler
