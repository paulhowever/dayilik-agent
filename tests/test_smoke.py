"""All features together in one database, as the bot starts them."""

from pathlib import Path

import planner.features as features_pkg
from planner.features import FEATURE_NAMES, load_features
from planner.scheduler import CORE_JOBS
from tests.fakes import make_env


def here() -> set[str]:
    """The packages of this copy: some features may be absent."""
    return {path.parent.name for path in Path(features_pkg.__file__).parent.glob("*/__init__.py")} | \
        {path.stem for path in Path(features_pkg.__file__).parent.glob("*.py")}


def test_every_feature_loads_and_job_ids_are_unique():
    # Scheduler.start adds jobs with replace_existing=True: a duplicate id would silently replace another job.
    features = load_features()
    assert {f.name for f in features} == set(FEATURE_NAMES) & here()
    ids = [j.id for j in CORE_JOBS] + [j.id for f in features for j in f.jobs()]
    assert len(ids) == len(set(ids)), sorted(i for i in ids if ids.count(i) > 1)


async def test_all_features_start_in_one_database(db, clock):
    env = await make_env(db, clock, features=load_features())
    assert len(env.ctx.features) == len(load_features())  # none failed on_startup
    assert env.tg.sent == []  # no «не запустилось» report
    assert env.ctx.morning_sections and env.ctx.reminder_rules


async def test_a_route_sets_the_topic_for_the_next_features_without_editing_the_message(db, clock):
    from planner.features.base import Feature, Route
    from tests.fakes import make_msg

    seen = []

    class Router(Feature):
        name, priority = "router", 1

        async def pre_intake(self, ctx, msg):
            return Route(topic="ритм")

    class Reader(Feature):
        name, priority = "reader", 2

        async def pre_intake(self, ctx, msg):
            seen.append(msg.topic)
            return None

    env = await make_env(db, clock, features=[Reader(), Router()])
    msg = make_msg("ответ", msg_id=5, thread_id=None, topic="general")
    routed, consumed = await env.ctx.intake.route(msg)
    assert seen == ["ритм"] and routed.topic == "ритм" and not consumed and msg.topic == "general"
