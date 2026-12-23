"""After «Пустить» the guest gets two lines and two buttons instead of
the wall of terms; «Здесь, в чате» turns that message into the consent; the terms themselves do not change."""

from datetime import UTC, datetime

from aiogram.types import CallbackQuery, Chat, Message, Update, User

from planner.services import access as acc
from planner.webapp.menu import MENU, MenuButtons, _menu_job
from tests.fakes import OWNER, telegram_error
from tests.test_access import UID, buttons, env, press, press_under, said, say, texts, to  # noqa: F401 - env: fixture
from tests.test_access_cleanup import deleted, record_ids, sent_id
from tests.test_access_menu import URL, web_app_urls, with_menu


async def tap(e, uid, msg_id, sent, data):
    """«data» pressed under the bot's message `sent`, which has the id `msg_id` in his chat; the last edit."""
    e.session.responses.setdefault("EditMessageText", True)
    e.n += 1
    shown = Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=Chat(id=uid, type="private"),
                    from_user=User(id=1, is_bot=True, first_name="bot"), text=sent.text, reply_markup=sent.reply_markup)
    query = CallbackQuery(id=str(e.n), from_user=User(id=uid, is_bot=False, first_name="X"), chat_instance="c",
                          message=shown, data=data)
    await e.dp.feed_update(e.bot, Update(update_id=e.n, callback_query=query))


async def here(e, uid=UID):
    """He taps «Здесь, в чате» under his live «пустили» message."""
    line = await e.access.repo.request_line(uid)
    await tap(e, uid, line, to(e, uid)[-1], acc.HERE)
    return line


def labels(m) -> list[str]:
    return [b.text for row in m.reply_markup.inline_keyboard for b in row] if m.reply_markup else []


async def test_let_in_is_two_lines_and_two_buttons_without_the_terms(env):  # noqa: F811
    with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    msg = to(env, UID)[-1]
    assert msg.text == said(acc.LET_IN) and msg.text.count("\n") == 1
    assert msg.text == said("{owner} пустил тебя.\nОткрой daylik: условия и настройка утра, это минута.")
    assert labels(msg) == ["Открыть daylik", "Здесь, в чате"]
    assert web_app_urls(msg) == [URL] and buttons(msg)[1] == acc.HERE
    assert "Коротко о данных" not in msg.text and said(acc.CONSENT) not in texts(env, UID)
    assert URL not in msg.text


async def test_let_in_without_an_address_names_the_menu_button_and_has_only_the_chat_button(env):  # noqa: F811
    with_menu(env, url="")
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    msg = to(env, UID)[-1]
    assert msg.text == said("{owner} пустил тебя.\nУсловия и настройка утра — в приложении: кнопка daylik слева от "
                            "поля ввода.")
    assert labels(msg) == ["Здесь, в чате"]


async def test_here_in_the_chat_edits_the_same_message_into_the_consent_and_agree_works(env):  # noqa: F811
    with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    msg = to(env, UID)[-1]
    n = len(to(env, UID))
    await here(env)
    edited = env.session.named("EditMessageText")[-1]
    assert edited.chat_id == UID and len(to(env, UID)) == n  # an edit, not a new message
    assert edited.text == said(acc.CONSENT) and buttons(edited) == ["acc:yes", acc.MORE]
    assert env.access.users[UID].consent_at is None  # reading is not agreeing
    more = await press_under(env, UID, msg, acc.MORE)  # «Подробнее» works as before
    assert more is not None and more.text == said(acc.CONSENT_FULL)
    await press_under(env, UID, msg, "acc:yes")
    assert env.ctx.tenants.get(UID) is not None and env.access.users[UID].active


async def test_agree_without_here_marks_the_let_in_message_as_the_record(env):  # noqa: F811
    ids = record_ids(env)
    with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    sent = sent_id(env, ids, said(acc.LET_IN))
    assert await env.access.repo.request_line(UID) == sent
    await env.access.outsider_button(UID, "acc:yes", None)  # from the Mini App: no message under the tap
    last = [m for m in env.session.named("EditMessageText") if m.chat_id == UID][-1]
    assert (last.message_id, last.text, last.reply_markup) == (sent, said(acc.AGREED), None)
    assert await env.access.repo.request_line(UID) is None


async def test_a_repeated_start_before_consent_shows_the_same_message_once(env):  # noqa: F811
    ids = record_ids(env)
    with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    first = sent_id(env, ids, said(acc.LET_IN))
    env.access._told.clear()
    await say(env, UID, "/start")
    assert texts(env, UID)[-1] == said(acc.LET_IN)
    second = await env.access.repo.request_line(UID)
    assert second is not None and second != first and first in deleted(env)


async def test_a_repeated_start_after_here_shows_the_consent_not_the_invitation(env):  # noqa: F811
    with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    await here(env)
    env.access._told.clear()
    await say(env, UID, "/start")
    assert texts(env, UID)[-1] == said(acc.CONSENT) and buttons(to(env, UID)[-1]) == ["acc:yes", acc.MORE]


async def test_revoke_before_consent_takes_the_menu_button_as_before(env):  # noqa: F811
    bot = with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    line = await env.access.repo.request_line(UID)
    assert await env.access.revoke(UID, wipe=False) == "отозвал: он ещё не начинал"
    assert await env.access.repo.request_line(UID) is None
    assert line in deleted(env) and str(UID) not in (await env.ctx.kv.get(acc.LETIN) or {})  # buttons go with it
    assert any(type(b).__name__ == "MenuButtonDefault" for chat, b in bot.calls if chat == UID)


async def test_the_job_repoints_the_let_in_message_with_both_buttons_when_the_address_changes(env):  # noqa: F811
    bot = with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    await _menu_job(env.ctx)
    assert bot.edits == []  # sent with this very address
    env.ctx.settings.webapp_url = "https://new.example.org"
    await _menu_job(env.ctx)
    await _menu_job(env.ctx)
    (chat, msg, markup), = bot.edits
    assert chat == UID and msg == await env.access.repo.request_line(UID)
    rows = markup.inline_keyboard
    assert rows[0][0].web_app.url == "https://new.example.org" and rows[1][0].callback_data == acc.HERE


async def test_the_job_leaves_the_consent_alone_after_here(env):  # noqa: F811
    bot = with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    await here(env)
    env.ctx.settings.webapp_url = "https://new.example.org"
    await _menu_job(env.ctx)
    assert bot.edits == []
    assert isinstance(env.ctx.extras[MENU], MenuButtons)


def test_the_terms_text_is_unchanged():
    assert acc.CONSENT.startswith("Это планер: кидаешь дела, фото и дедлайны своими словами")
    assert "Согласен — жми кнопку, без неё бот молчит." in acc.CONSENT and "Коротко о данных:" in acc.CONSENT


async def test_after_agreeing_the_invitation_is_no_longer_open(env):  # noqa: F811
    """The entry itself stays (the owner's base is not written at a guest's consent, test_scenario_owner); the line
    is gone, so nothing counts it as open and the job never touches the record."""
    with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    assert await env.access.invite_open(UID) is not None
    await press(env, UID, "acc:yes")
    assert await env.access.invite_open(UID) is None


async def test_a_tap_on_a_replaced_invitation_leaves_the_live_one_alone(env):  # noqa: F811
    with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    old, old_msg = await env.access.repo.request_line(UID), to(env, UID)[-1]
    env.session.fail_next("DeleteMessage", telegram_error("bad_request", "Bad Request: message can't be deleted"))
    env.access._told.clear()
    await say(env, UID, "/start")  # the second copy; the first stays in his chat with live buttons
    live = await env.access.repo.request_line(UID)
    assert live != old
    await tap(env, UID, old, old_msg, acc.HERE)  # he taps the stale one
    edited = env.session.named("EditMessageText")[-1]
    assert edited.message_id == old and edited.text == said(acc.CONSENT)  # only the tapped message changes
    assert await env.access.repo.request_line(UID) == live and await env.access.invite_open(UID) == live
    env.access._told.clear()
    n = len(to(env, UID))
    await say(env, UID, "/start")
    assert len(to(env, UID)) == n + 1 and texts(env, UID)[-1] == said(acc.LET_IN)  # still the invitation, one copy


async def test_the_invitation_stays_open_when_its_edit_to_the_consent_fails(env):  # noqa: F811
    with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    env.session.fail_next("EditMessageText", telegram_error("bad_request", "Bad Request: message to edit not found"))
    line = await here(env)
    assert await env.access.invite_open(UID) == line  # it still shows the invitation: the job keeps re-pointing it
