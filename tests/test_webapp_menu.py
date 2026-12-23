"""The Mini App's address and menu button: WEBAPP_URL over the quick tunnel,
a button per approved person in his private chat, set again only when the address changes."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from aiogram.types import MenuButtonDefault, MenuButtonWebApp

from planner.webapp.menu import MENU, MenuButtons, at_door, current_url, people


def conf(**kw):
    base = {"webapp_port": 8088, "webapp_url": "", "webapp_tunnel": ""}
    return SimpleNamespace(**(base | kw))


def tunnel(hostname: str | None = "abc-def.trycloudflare.com", status: int = 200):
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if hostname is None:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(status, json={"hostname": hostname})

    return httpx.MockTransport(handle), seen


async def test_webapp_url_wins_over_the_tunnel():
    transport, seen = tunnel()
    found = await current_url(conf(webapp_url="https://bot.example.org/", webapp_tunnel="cf:2000"), transport)
    assert found == "https://bot.example.org/"
    assert seen == []


async def test_the_tunnel_gives_its_hostname():
    transport, seen = tunnel()
    assert await current_url(conf(webapp_tunnel="cloudflared:2000"), transport) == "https://abc-def.trycloudflare.com"
    assert seen == ["http://cloudflared:2000/quicktunnel"]


@pytest.mark.parametrize("make", [lambda: tunnel(None), lambda: tunnel(status=500), lambda: tunnel("")])
async def test_a_silent_tunnel_gives_none(make):
    transport, _ = make()
    assert await current_url(conf(webapp_tunnel="cloudflared:2000"), transport) is None


async def test_no_address_or_server_off_gives_none():
    transport, seen = tunnel()
    assert await current_url(conf(), transport) is None
    assert await current_url(conf(webapp_port=0, webapp_url="https://x.org"), transport) is None
    assert seen == []


class FakeBot:
    def __init__(self, fail: set[int] | None = None) -> None:
        self.calls: list[tuple[int, object]] = []
        self.fail = fail or set()
        self.edits: list[tuple[int, int, Any]] = []  # (chat, message, reply_markup)
        self.edit_error: Exception | None = None

    async def edit_message_reply_markup(self, *, chat_id: int, message_id: int, reply_markup: Any) -> bool:
        self.edits.append((chat_id, message_id, reply_markup))
        if self.edit_error is not None:
            raise self.edit_error
        return True

    async def set_chat_menu_button(self, *, chat_id: int, menu_button: object) -> bool:
        self.calls.append((chat_id, menu_button))
        if chat_id in self.fail:
            raise RuntimeError("Forbidden: bot was blocked by the user")
        return True


async def test_a_new_address_sets_a_button_per_person_and_the_same_one_sets_none():
    bot = FakeBot()
    menu = MenuButtons(bot)
    assert await menu.sync("https://a.trycloudflare.com", [1, 2]) == 2
    assert [c for c, _ in bot.calls] == [1, 2]
    button = bot.calls[0][1]
    assert isinstance(button, MenuButtonWebApp)
    assert button.web_app.url == "https://a.trycloudflare.com"
    assert button.text == "daylik"
    bot.calls.clear()
    assert await menu.sync("https://a.trycloudflare.com", [1, 2]) == 0
    assert bot.calls == []
    assert await menu.sync("https://b.trycloudflare.com", [1, 2]) == 2


async def test_no_address_touches_no_button():
    bot = FakeBot()
    menu = MenuButtons(bot)
    await menu.sync("https://a.trycloudflare.com", [1])
    bot.calls.clear()
    assert await menu.sync(None, [1, 2]) == 0
    assert bot.calls == []


async def test_a_telegram_error_on_one_does_not_stop_the_rest_and_is_retried(caplog):
    bot = FakeBot(fail={2})
    menu = MenuButtons(bot)
    assert await menu.sync("https://a.trycloudflare.com", [1, 2, 3]) == 2
    assert [c for c, _ in bot.calls] == [1, 2, 3]
    assert "trycloudflare" not in caplog.text  # no address in the log
    bot.calls.clear()
    bot.fail = set()
    assert await menu.sync("https://a.trycloudflare.com", [1, 2, 3]) == 1  # only the one that failed
    assert [c for c, _ in bot.calls] == [2]


async def test_a_newcomer_gets_the_button_on_the_next_run():
    bot = FakeBot()
    menu = MenuButtons(bot)
    await menu.sync("https://a.trycloudflare.com", [1])
    bot.calls.clear()
    assert await menu.sync("https://a.trycloudflare.com", [1, 5]) == 1
    assert [c for c, _ in bot.calls] == [5]


async def test_reset_gives_the_default_button_and_forgets_him():
    bot = FakeBot()
    menu = MenuButtons(bot)
    await menu.sync("https://a.trycloudflare.com", [1, 2])
    bot.calls.clear()
    await menu.reset(2)
    assert len(bot.calls) == 1
    assert bot.calls[0][0] == 2 and isinstance(bot.calls[0][1], MenuButtonDefault)
    bot.calls.clear()
    assert await menu.sync("https://a.trycloudflare.com", [1, 2]) == 1  # back in: set again


async def test_reset_survives_a_telegram_error():
    menu = MenuButtons(FakeBot(fail={2}))
    await menu.reset(2)  # no raise


def test_people_are_the_owner_the_approved_and_the_waiting():
    """The waiting and the let-in-not-agreed get the button too (their door); the rejected and banned do not."""
    users = {
        2: SimpleNamespace(status="approved", consent_at="2026-11-01"),
        3: SimpleNamespace(status="approved", consent_at=None),  # let in, never agreed
        4: SimpleNamespace(status="blocked", consent_at="2026-11-01"),  # revoked
        5: SimpleNamespace(status="pending", consent_at=None),
        6: SimpleNamespace(status="blocked", consent_at=None),  # rejected or banned
    }
    ctx = SimpleNamespace(owner=SimpleNamespace(id=1), access=SimpleNamespace(users=users))
    assert people(ctx) == [1, 2, 3, 5]
    assert [uid for uid in people(ctx) if at_door(ctx, uid)] == [3, 5]
    assert not at_door(ctx, 99)  # never sent /start: not at the door, and not in people either
    assert people(SimpleNamespace(owner=SimpleNamespace(id=1), access=None)) == [1]


async def test_one_at_the_door_gets_the_same_button_and_it_stays_once_in():
    bot = FakeBot()
    menu = MenuButtons(bot)
    assert await menu.sync("https://a.org", [1, 5], door={5}) == 2
    assert [(c, b.text) for c, b in bot.calls] == [(1, "daylik"), (5, "daylik")]
    bot.calls.clear()
    assert await menu.sync("https://a.org", [1, 5], door={5}) == 0
    assert await menu.sync("https://a.org", [1, 5]) == 0  # he agreed: the same address, the same name, nothing to set
    assert bot.calls == []


async def test_prune_resets_the_ones_who_left_and_retries_a_failed_reset():
    bot = FakeBot()
    menu = MenuButtons(bot)
    await menu.sync("https://a.org", [1, 2, 3])
    bot.fail = {3}
    await menu.reset(3)  # Telegram refused: the job tries again
    bot.calls.clear()
    bot.fail = set()
    await menu.prune([1])
    assert sorted((c, type(b).__name__) for c, b in bot.calls) == [(2, "MenuButtonDefault"), (3, "MenuButtonDefault")]
    bot.calls.clear()
    await menu.prune([1])
    assert bot.calls == []  # done once


async def test_revoking_a_person_resets_his_button():
    """decisions.revoke asks the menu (on the owner's extras) for the default button."""
    from planner.services.access import decisions

    bot = FakeBot()
    menu = MenuButtons(bot)

    class FakeTenants:
        async def remove(self, uid):
            return None

    class FakeRepo:
        async def revoke(self, uid, owner, now):
            return SimpleNamespace(status="blocked", consent_at="x")

    async def tell(uid, text, markup=None):
        return None

    async def export(uid):
        return None

    acc = SimpleNamespace(
        users={7: SimpleNamespace(status="approved", consent_at="2026-11-01")},
        tenants=FakeTenants(), repo=FakeRepo(), owner_id=1, now=lambda: None,
        main=SimpleNamespace(extras={MENU: menu}), _tell=tell, _send_export=export,
    )
    await decisions.revoke(acc, 7, wipe=False)  # type: ignore[arg-type]
    assert [(c, type(b).__name__) for c, b in bot.calls] == [(7, "MenuButtonDefault")]


@pytest.mark.parametrize("wiped", [True, False])
async def test_forgetting_himself_resets_his_button(wiped):
    """lifetime.forget drops the Mini App button too, whether the folder wipe worked or not."""
    from planner.services.access import lifetime

    bot = FakeBot()
    menu = MenuButtons(bot)

    class FakeTenants:
        async def remove(self, uid):
            return None

    class FakeRepo:
        async def revoke(self, uid, by, now):
            return SimpleNamespace(status="approved")

        async def delete(self, uid):
            return None

    async def wipe(uid):
        return wiped

    async def tell(uid, text, markup=None):
        return None

    acc = SimpleNamespace(
        users={7: SimpleNamespace(status="approved")}, tenants=FakeTenants(), repo=FakeRepo(),
        main=SimpleNamespace(extras={MENU: menu}), _wipe=wipe, _tell=tell, now=lambda: datetime(2026, 11, 16),
    )
    await lifetime.forget(acc, 7)  # type: ignore[arg-type]
    assert [(c, type(b).__name__) for c, b in bot.calls] == [(7, "MenuButtonDefault")]
