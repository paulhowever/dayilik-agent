"""A message in the chat with the bot meets the features' pre_intake before the model (a workout
mark is taken by code, the model is not paid for it)."""

from planner.features.base import TAKEN, Feature
from planner.services.chat import chat_text
from tests.fakes import make_env, make_msg


class Taker(Feature):
    name = "taker"

    def __init__(self) -> None:
        self.seen: list[str] = []

    async def pre_intake(self, ctx, msg):
        self.seen.append(msg.text)
        return TAKEN if msg.text.startswith("взять") else None


async def test_a_feature_takes_a_chat_message_before_the_model(db, clock):
    taker = Taker()
    e = await make_env(db, clock, features=[taker])
    await chat_text(e.ctx, make_msg("взять это", 5, topic="bot"))
    assert taker.seen == ["взять это"]
    assert e.llm.calls == []  # taken: no model


async def test_a_message_no_feature_takes_goes_to_the_model(db, clock):
    taker = Taker()
    e = await make_env(db, clock, features=[taker])
    await chat_text(e.ctx, make_msg("что сегодня?", 6, topic="bot"))
    assert taker.seen == ["что сегодня?"]
    assert "assistant" in [task for task, _, _ in e.llm.calls]
