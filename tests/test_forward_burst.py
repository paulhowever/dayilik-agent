"""Ten forwards from «Избранное» sent within seconds: each one is recorded
and gets its own receipt, none is lost or merged into another, and the parse is told who each was forwarded from.
How many chat turns that takes is left open on purpose: batching them is the idea."""

import asyncio
import re
from datetime import datetime, timezone

from aiogram.types import Message, MessageOriginHiddenUser, Update, User

from tests.fakes import OWNER
from tests.test_capture import BOT, FORUM, env, news  # noqa: F401  (env: the fixture)


def forward(msg_id: int, text: str) -> Message:
    when = datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc)
    return Message(message_id=msg_id, date=when, chat=FORUM, message_thread_id=BOT, is_topic_message=True,
                   from_user=User(id=OWNER, is_bot=False, first_name="P"), text=text,
                   forward_origin=MessageOriginHiddenUser(date=when, sender_user_name="Избранное"))


async def test_ten_forwards_at_once_are_ten_items_and_ten_receipts(env):  # noqa: F811
    env.llm.rules = {}
    env.llm.responses["assistant"] = lambda content: news(topic="summary", lines=_line_of(content))(content)
    updates = [Update(update_id=i, message=forward(300 + i, f"купить вещь {i}")) for i in range(10)]
    await asyncio.gather(*(env.dp.feed_update(env.bot, u) for u in updates))  # polling runs updates as tasks
    receipts = [s for s in env.tg.sent if s.buttons() and s.buttons()[0].endswith(":undo")]
    assert len(receipts) == 10
    titles = sorted(i.title for i in await env.ctx.items.query())
    assert titles == sorted(f"купить вещь номер {i} до 24.11" for i in range(10))  # each its own, none twice
    parsed = [content for task, _, content in env.llm.calls if task == "parse"]
    assert parsed and all("Переслано от: Избранное" in c for c in parsed)


def _line_of(content: str) -> str:
    """The model's capture line for the forward it was shown: «купить вещь N» → «купить вещь номер N до 24.11»."""
    n = re.search(r"купить вещь (\d)", content).group(1)  # type: ignore[union-attr]
    return f"купить вещь номер {n} до 24.11"
