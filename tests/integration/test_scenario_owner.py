"""The owner in his forum: of a guest's «Согласен» he gets one line in his «бот»
topic, «✅ <имя> согласился и начал», and nothing else of his changes — no other message, no edit of his, no call
of his model, his base and his own jobs as they were. Through the production dispatcher (guest_live)."""

from datetime import datetime, time

from planner.features import load_features
from planner.models import Item, ItemStatus, ItemType
from tests.fakes import CHAT
from tests.integration.harness import BOT_THREAD, OWNER, Live, private, says
from tests.integration.test_guest_edges import UID, guest_live, say_as
from tests.test_study import FRI, MSK

# what of the owner's base a guest's consent could touch
TABLES = ("items", "settings", "journal", "messages", "reminders", "outbox", "assistant_turns", "proactive_log",
          "captures", "topics", "chat_actions", "pending_inputs")


async def his_base(live: Live) -> dict[str, list[tuple]]:
    return {t: [tuple(r) for r in await live.ctx.db.fetchall(f"SELECT * FROM {t} ORDER BY rowid")] for t in TABLES}


def his_own_jobs(live: Live) -> list[str]:
    return sorted(j.id for j in live.ctx.scheduler.sched.get_jobs() if not j.id.startswith(f"{UID}:"))


async def test_a_guests_consent_is_one_line_in_his_bot_topic_and_nothing_else(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await live.ctx.items.insert(Item(type=ItemType.TASK, title="созвон с научником", topic="summary",
                                     status=ItemStatus.ACTIVE, start_at=datetime.combine(FRI, time(15), tzinfo=MSK)))
    await say_as(live, UID, "/start")
    await live.press(f"acc:ok:{UID}", under=1, chat=private(OWNER), thread=None, user=OWNER)
    base, jobs = await his_base(live), his_own_jobs(live)

    mark = live.api.mark()
    await live.press("acc:yes", under=1, chat=private(UID), thread=None, user=UID)
    assert live.ctx.tenants.get(UID) is not None  # he started

    (line,) = [m for m in live.api.sends(since=mark) if m.chat_id != UID]
    assert line.chat_id == CHAT and line.message_thread_id == BOT_THREAD
    assert line.text == "✅ <b>Гость</b> согласился и начал в чате"
    assert line.reply_markup is None
    assert all(e.chat_id == UID for e in live.api.edits(since=mark))  # only his consent message is rewritten
    assert live.api.pins(since=mark) == [] and live.api.deletes(since=mark) == []
    assert live.gpt.asked() == []
    assert await his_base(live) == base and his_own_jobs(live) == jobs

    # the guest's first words are his own business too: not a line, not a row of the owner's
    live.guest_gpt[UID].on("assistant", says("ок"))
    mark = live.api.mark()
    await say_as(live, UID, "что у меня завтра?")
    assert [m.chat_id for m in live.api.sends(since=mark)] == [UID]
    assert (await his_base(live))["items"] == base["items"] and live.gpt.asked() == []


async def test_his_help_and_settings_are_as_they_were(make_live):
    """The study feature's guest pieces stay the guests': his /help has the study lines main had and no /study, his
    /settings has no study_group."""
    live = await make_live(features=load_features())
    await live.say("/help")
    mark = live.api.mark()
    await live.press_label("Все команды")  # the short map first, the full list in the same message
    help_text = "\n".join([m.text for m in live.api.edits(since=mark)] + live.api.texts(since=mark))  # the rest follows
    assert "/pairs [завтра|неделя] — пары группы; /day — сегодня и завтра; /dd — дедлайны по учёбе" in help_text
    assert "/study" not in help_text
    mark = live.api.mark()
    await live.say("/settings")
    assert all("study_group" not in t for t in live.api.texts(since=mark))
