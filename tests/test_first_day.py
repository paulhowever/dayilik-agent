"""A guest's first day: a short WELCOME, then one hint line under his first
receipt and one under his first answer, each once in his life (a state: flag in his own base); never the owner's."""

import pytest

from planner.services import access as acc
from planner.services import hints
from planner.services.access.decisions import WELCOME
from tests.fakes import OWNER, live_env
from tests.test_access import UID, Welcome, let_in, make_access, say, started, stopped, texts
from tests.test_capture import news, says


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    await make_access(e, tmp_path, features=[Welcome()])
    yield e
    await stopped(e)


def hinted(e, uid, line) -> list[str]:
    return [t for t in texts(e, uid) if line in t]


async def test_welcome_says_what_it_is_in_two_paragraphs_with_three_examples():
    """The welcome teaches the genre by three phrases, not by «кидай всё», in two paragraphs:
    no list, no «⚙️» (the app may have no address), the time of his morning."""
    text = WELCOME
    assert text.count("\n\n") == 1 and "•" not in text and "«сдать отчёт до пятницы»" in text
    assert "«напомни в 18:00" in text and "фото расписания" in text and "Не то" in text
    assert "⚙️" not in text and "{time}" in text and text.startswith("Готово, это твой планер")


async def test_the_consent_starts_with_what_the_planner_is():
    assert acc.CONSENT.startswith("Это планер: кидаешь дела, фото и дедлайны своими словами")
    assert "Коротко о данных:" in acc.CONSENT and acc.AGREED.endswith("✅ согласен")


async def test_the_first_receipt_teaches_not_that_once(env):
    t = await let_in(env)
    t.llm.responses["assistant"] = news(topic="summary", lines="сдать лабу до 20.10")
    await say(env, UID, "надо сдать лабу до 20.10")
    t.llm.responses["assistant"] = news(topic="summary", lines="купить кабель до 21.10")
    await say(env, UID, "купить кабель до 21.10")
    t.llm.responses["assistant"] = news(topic="summary", lines="купить хлеб")
    await say(env, UID, "купить хлеб")
    receipts = [x for x in texts(env, UID) if "📌" in x]
    assert len(receipts) == 3  # an undated first deed hears the truth about it first, «Не то» rides on the next receipt
    assert hints.UNDATED in receipts[0] and hints.FIRST_RECEIPT in receipts[1]
    assert not any(h in receipts[2] for h in (hints.UNDATED, hints.FIRST_RECEIPT))


async def test_the_first_answer_teaches_questions_once(env):
    t = await let_in(env)
    t.llm.responses["assistant"] = says("Пока ничего.")
    await say(env, UID, "что у меня завтра?")
    await say(env, UID, "а послезавтра?")
    answers = [x for x in texts(env, UID) if "Пока ничего" in x]
    assert len(answers) == 2
    assert hints.FIRST_ANSWER in answers[0] and hints.FIRST_ANSWER not in answers[1]


async def test_the_owner_never_gets_the_hints(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="сдать лабу до 20.10")
    await say(env, OWNER, "надо сдать лабу до 20.10")
    env.llm.responses["assistant"] = says("Пока ничего.")
    await say(env, OWNER, "что завтра?")
    assert any("Пока ничего" in x for x in texts(env, OWNER))  # he was answered, just without the hint
    assert not hinted(env, OWNER, hints.FIRST_RECEIPT) and not hinted(env, OWNER, hints.FIRST_ANSWER)
