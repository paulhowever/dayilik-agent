"""A guest's old receipt after /forget: his new base numbers captures from 1 again, and «Не то» under a receipt
of his first life (still in his chat) must not take back what his new capture #1 recorded."""

from planner.models import Item, ItemStatus, ItemType
from tests import test_access
from tests.test_access import UID, let_in, press

env = test_access.env


async def test_an_old_receipt_button_after_forget_undoes_nothing(env):
    await let_in(env)
    await press(env, UID, "acc:fg")
    env.access.monotonic = lambda: 10**9  # past the throttle
    t = await let_in(env)
    assert t is not None
    item_id = await t.items.insert(Item(type=ItemType.TASK, title="новое дело", topic="private",
                                        status=ItemStatus.ACTIVE, source_chat_id=UID, source_msg_id=900))
    item_id = getattr(item_id, "id", item_id)
    now = env.ctx.clock.now().isoformat()
    await t.db.execute(
        "INSERT INTO captures (id, chat_id, thread_id, src_msg_id, src_topic, src_date, src_kind, bot_msg_id, topic,"
        " lines, text, state, group_id, item_ids, kept_ids, created_at) VALUES (1, ?, NULL, 900, 'private', ?, "
        "'text', 901, 'private', '[]', 'новое дело', 'recorded', NULL, ?, '[]', ?)",
        (UID, now, f"[{item_id}]", now))
    await press(env, UID, "cap:1:undo", text="квитанция из прошлой жизни")  # its message id is not 901
    assert (await t.items.get(item_id)).is_open
