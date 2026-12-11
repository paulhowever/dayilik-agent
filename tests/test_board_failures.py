"""The plan posts when Telegram refuses an edit. «Message to edit not found» sends the post again (tested in
test_board.py); any other refusal — flood control (429), «can't parse entities», a dropped connection — must not
leave the post stale with only a line in the log: the owner reads his plan there."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import EditMessageText

from planner.features.board import BoardFeature, service
from planner.features.base import JobSpec
from planner.models import Item, ItemStatus, ItemType
from planner.scheduler import Scheduler
from tests.fakes import live_env
from tests.integration.harness import SUMMARY, Live

MSK = ZoneInfo("Europe/Moscow")
NEW_LINE = "• 11:00 позвонить в банк"
METHOD = EditMessageText(chat_id=1, message_id=1, text="x")


@pytest.fixture
async def plan(db, clock, tmp_path):
    """The prod wiring with the board, its real debounce task (delay 0: it runs at the next loop turn, no sleep),
    and a plan with one item on it, posted. Returns the Live."""
    board = BoardFeature(delay=0)
    live = Live(await live_env(db, clock, features=[board], data_dir=str(tmp_path)))
    live.board = board
    await live.ctx.items.insert(Item(type=ItemType.TASK, title="купить воду", topic="work", status=ItemStatus.ACTIVE,
                                     start_at=datetime(2026, 10, 16, tzinfo=MSK), all_day=True))
    await board.refresh_job(live.ctx)
    yield live
    await board.on_shutdown(live.ctx)
    await live.bot.session.close()


async def add_an_item(live) -> None:
    """A change of the plan: the board is marked dirty and its debounce task will refresh it."""
    async with live.ctx.actions.group("create", actor="user") as g:
        await g.save(None, Item(type=ItemType.EVENT, title="позвонить в банк", topic="work", status=ItemStatus.ACTIVE,
                                start_at=datetime(2026, 10, 16, 11, 0, tzinfo=MSK)))


def post_of(live, thread):
    (post,) = live.api.in_threads((thread,))
    return live.api.msg_id(post)


def shown(live, post_id, since):
    """The texts the post was edited to, in order."""
    return [e.text for e in live.api.edits(since=since) if e.message_id == post_id]


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(TelegramRetryAfter(method=METHOD, message="Too Many Requests: retry after 5", retry_after=5),
                     id="429 flood control"),
        pytest.param(TelegramBadRequest(method=METHOD, message="Bad Request: can't parse entities: unsupported tag"),
                     id="can't parse entities"),
        pytest.param(ConnectionError("connection reset"), id="the connection drops"),
    ],
)
async def test_a_refused_edit_of_the_plan_post_is_retried_or_told_to_the_owner_once(plan, failure):
    live = plan
    post = post_of(live, SUMMARY)
    live.api.session.fail_next("EditMessageText", failure)
    mark = live.api.mark()
    await add_an_item(live)
    await live.board.flush(live.ctx)  # the debounced refresh runs, its edit is refused
    await live.board.flush(live.ctx)  # the next chance: whatever the code scheduled or left pending
    retried = any(NEW_LINE in text for text in shown(live, post, mark))
    told = live.api.sends(since=mark)
    assert retried or len(told) == 1, "the plan post is stale and the owner was not told"
    assert len(told) <= 1  # one line at most, not one per change


async def test_a_deleted_plan_post_is_sent_again_once_through_the_real_messenger(plan):
    live = plan
    old = post_of(live, SUMMARY)
    live.api.session.fail_next("EditMessageText", TelegramBadRequest(
        method=METHOD, message="Bad Request: message to edit not found"))
    mark = live.api.mark()
    await add_an_item(live)
    await live.board.flush(live.ctx)
    (new,) = live.api.in_threads((SUMMARY,), since=mark)  # BotMessenger turns «not found» into a re-send
    assert NEW_LINE in new.text and live.api.msg_id(new) != old
    assert (await live.ctx.kv.get(service.STATE))["summary"]["id"] == live.api.msg_id(new)


async def test_a_not_modified_answer_is_not_a_failure(plan):
    live = plan
    live.api.session.fail_next("EditMessageText", TelegramBadRequest(
        method=METHOD, message="Bad Request: message is not modified: specified new message content is the same"))
    mark = live.api.mark()
    await add_an_item(live)
    await live.board.flush(live.ctx)  # Telegram says the post already shows this text: nothing to do
    await live.board.refresh_job(live.ctx)  # and the post is known to be current: no second try
    assert live.api.sends(since=mark) == [] and live.api.edits(since=mark) == []


async def test_a_refused_edit_in_the_daily_job_is_reported_by_the_scheduler(plan):
    # The job path already tells him (once a day, in «бот»): only the debounced refresh above is silent.
    live = plan
    live.api.session.fail_next("EditMessageText", TelegramRetryAfter(method=METHOD, message="flood", retry_after=5))
    live.api.session.fail_next("EditMessageText", TelegramRetryAfter(method=METHOD, message="flood", retry_after=5))
    await live.ctx.items.insert(Item(type=ItemType.TASK, title="оплатить интернет", topic="work",
                                     status=ItemStatus.ACTIVE, start_at=datetime(2026, 10, 17, tzinfo=MSK),
                                     all_day=True))
    mark = live.api.mark()
    (job,) = live.board.jobs()
    await Scheduler(live.ctx)._runner(JobSpec(job.id, job.func, schedule="00:05"))()
    assert any("board.daily упала" in text for text in live.api.texts(since=mark))
