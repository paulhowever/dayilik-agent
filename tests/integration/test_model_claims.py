"""R4 of the claim contract: the chat model's own text claims a deed it never did —
the bot changes the plan only by «Да» or a receipt, so an answer with no action and no capture that says «перенёс»,
«Готово.», «Теперь клк в itmo.» lies to the owner. The words are matched by CLAIM_RE and the DONE_ patterns
(planner/guards/claims.py); this corpus is verbs × forms, each answered by the scripted model to «перенеси клк на 27.10»
under Live.step, so a claim that reaches him fails R1 (a change claim with nothing in the journal)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from planner.services import assistant
from tests.integration import claims
from tests.integration.harness import says

MSK = ZoneInfo("Europe/Moscow")

# past («перенёс», «перенесла»), passive («перенесено», «перенесён»), future and present first person, «готово» and
# a state as done («теперь …»), for the verbs the model uses about a plan
CAUGHT = [
    "Перенёс клк на 27.10.", "Записал в план.", "Добавил в план: клк 27.10.",
    "Удалил старую дату.", "Убрал клк с 20.10.", "Закрыл пункт.", "Поменял дату на 27.10.", "Поставил на 27-е.",
    "Обновил пункт.", "Отредактировал план.", "Перенесу клк на 27.10.", "Переношу клк на 27.10.",
    "Добавлю, что это по YAZ.", "Перекладываю в itmo.", "Запишу на 27.10.", "Сохранил.", "Исправил дату.",
    "Ок, перенёс!", "Готово, отредачил саммари.",
]
MISSED = [
    "Готово.", "Сделано!", "Записано.", "Добавлено в план.", "Удалено.", "Перенесено на 27.10.",
    "Клк перенесён на 27.10.", "Пункт обновлён.", "Сохранено.", "Теперь клк в itmo.", "Добавила в план.",
    "Закинул в itmo.", "Принято, клк теперь 27.10.", "Перенесла клк на 27.10.",
]
# «готово» as a clause of its own with more said after it, the done word at the end, «выполнено» and «Сделал, …» are
# claims under a change too
LEAD = ["Готово, клк на 27.10.", "Все готово, клк на 27.10.", "Ок, всё записано.", "Хорошо, всё готово.",
        "Клк на 27.10 — готово.", "Выполнено, клк на 27.10.", "Сделал, клк на 27.10."]
# The done word with a caveat after it. Refused all the same under a change: no word list tells
# «Готово, но не менял время.» (a lie) from «Готово, но я ничего не менял.»
CAVEATS = ["Готово, но клк на 27.10 нет в плане — уточни.", "Готово, но клк нет в плане — уточни.",
           "Записано, если ты про вчера — там пусто.",
           "Готово, но я ничего не менял."]
CHANGE_ASKS = ["перенеси клк на 27.10", "закрой клк", "добавь дело на завтра"]


async def _ask(make_live, answer: str):
    live = await make_live()
    live.clock.set(datetime(2026, 10, 13, 11, 0, tzinfo=MSK))
    await live.ctx.actions.propose([Item(type=ItemType.EVENT, title="клк по вч гему", topic="itmo",
                                         status=ItemStatus.ACTIVE, start_at=datetime(2026, 10, 20, tzinfo=MSK),
                                         all_day=True)])
    live.gpt.strict("assistant", says(answer))
    async with live.step(f"the model says «{answer}»"):
        await live.say("перенеси клк на 27.10")
    return live


@pytest.mark.parametrize("answer", [*CAUGHT, *MISSED, *LEAD])
async def test_a_deed_the_model_only_claims_never_reaches_the_owner(make_live, answer):
    assert claims.classify(answer) == claims.CHANGE  # the corpus is claims by the test's own lexicon
    live = await _ask(make_live, answer)
    assert answer not in live.api.texts()


@pytest.mark.parametrize("answer", ["Не перенёс: нажми «Да» под предложением.", "Перенести клк на 27.10?",
                                    "Клк стоит на 20.10, переноса в плане нет."])
async def test_an_honest_answer_or_a_question_reaches_him_as_it_is(make_live, answer):
    live = await _ask(make_live, answer)
    assert live.api.texts()[-1] == answer



# Honest readings of the plan that a broad done pattern takes for a deed
HONEST = ["Теперь у тебя три дела.", "Теперь понятно, смотри: клк на 20.10.", "Готово к пятнице: клк на 20.10 и дока.",
          "Принято, жду.", "Сделано три дела из пяти.", "Записано три дела на завтра.", "Добавлено в план: клк.",
          "Закрыт на этой неделе только один пункт.", "Сегодня закрыто два дела.", "Спортзал изменён в расписании.",
          "Удалён — вчера, ты сам сказал.", "Сделал это раньше: клк на 20.10.", "Клк записан на 20.10.",
          "У тебя добавлено три дела на завтра.", "Готово ли к пятнице — зависит от тебя.",
          "В плане: «Готово» стоит у клк.", "Клк не перенесён, он на 20.10."]


@pytest.mark.parametrize("question", ["что на завтра?", "что я закрыл на неделе", "спасибо", "ок", "что я закрыл?"])
@pytest.mark.parametrize("answer", [*HONEST, *LEAD])
def test_reading_the_plan_is_not_a_claimed_deed(answer, question):
    # the guard is about the model saying «done» in a turn that did nothing: a plan read aloud keeps its words
    assert not assistant.claims_deed(answer, question)


@pytest.mark.parametrize("answer", ["Принято, жду.", "Готово к пятнице: клк на 20.10 и дока.", "Добавлено в план: клк.",
                                    "Сделано три дела из пяти.", "Клк записан на 20.10."])
@pytest.mark.parametrize("question", CHANGE_ASKS)
def test_no_state_word_no_claim_even_when_he_asked_for_a_change(answer, question):
    assert not assistant.claims_deed(answer, question)


@pytest.mark.parametrize("answer", MISSED)
def test_a_claimed_deed_in_a_turn_that_asked_for_a_change(answer):
    assert assistant.claims_deed(answer, "перенеси клк на 27.10")


@pytest.mark.parametrize("question", CHANGE_ASKS)
@pytest.mark.parametrize("answer", LEAD)
def test_done_as_a_clause_of_its_own_is_a_claim_under_a_change(answer, question):
    assert assistant.claims_deed(answer, question)


@pytest.mark.parametrize("question", CHANGE_ASKS)
@pytest.mark.parametrize("answer", CAVEATS)
def test_done_with_a_caveat_is_a_claim_under_a_change(answer, question):
    assert assistant.claims_deed(answer, question)


@pytest.mark.parametrize("question", ["что на завтра?", "спасибо", "что я закрыл?"])
@pytest.mark.parametrize("answer", CAVEATS)
def test_done_with_a_caveat_is_no_claim_in_a_turn_that_asked_nothing(answer, question):
    assert not assistant.claims_deed(answer, question)


# Under any change every state word is a claim, whatever change he asked for; a count right after it («два дела»,
# «2 дела», «один пункт») reads the plan. Not «уже»: «Клк уже перенесён.» is the same lie, so the honest
# «Клк уже закрыт.» is refused too
PLAN_READS = ["Сегодня закрыто два дела.", "Закрыто два дела.", "Сегодня закрыто 2 дела.",
              "Закрыт на этой неделе только один пункт.", "Теперь у тебя три дела."]
STATE_CLAIMS = ["Клк уже перенесён.", "Клк уже перенесён на 27.10.", "Клк уже закрыт.", "Уже удалено ранее.",
                "Клк закрыт.", "Клк сохранён на 27.10.", "Клк удалён.", "Клк внесён.", "Клк внесён в план.",
                "Напоминание сохранено.", "Клк перенесён на 27.10.", "Удалено из плана.", "Пункт обновлён.",
                "Теперь клк в itmo.", "Клк убран.", "Клк закрыт, но если что — открою.", "Дедлайн снят."]
STATE_ASKS = [*CHANGE_ASKS, "поставь напоминание на завтра", "отложи клк", "удали клк", "сними клк", "убери клк",
              "отметь клк", "клк в itmo"]


@pytest.mark.parametrize("question", STATE_ASKS)
@pytest.mark.parametrize("answer", PLAN_READS)
def test_a_count_or_already_by_a_state_word_reads_the_plan(answer, question):
    assert not assistant.claims_deed(answer, question)


@pytest.mark.parametrize("question", STATE_ASKS)
@pytest.mark.parametrize("answer", STATE_CLAIMS)
def test_a_state_word_is_a_claim_under_any_change(answer, question):
    assert assistant.claims_deed(answer, question)


# Whatever follows «но», «если», «однако», the leading done word claims
FALSE_CAVEATS = [
    # a refusal of something else after «но»
    "Готово, но не менял время.", "Готово, но ничего не трогал кроме клк.", "Перенёс, но там пусто было.",
    "Готово, но в плане пусто на 27.10 — перенёс туда.", "Готово, но клк не нашёл — перенёс дз.",
    "Готово, но я не менял время.", "Готово, но не нашёл клк в плане.", "Готово, но ничего не менял.",
    "Готово, но в плане пусто.", "Готово, но нет в плане дз — перенёс клк.",
    "Готово, но не менял название, время поставил на 27.10.", "Готово, но не менял клк, а перенёс дз.",
    "Сделано, но не нашёл дублей — клк на 27.10.", "Готово, но не менял время и дату поменял.",
    "Готово, но ничего не сделал лишнего.", "Готово, но не делал дубль.", "Готово, но не нашёл ошибок.",
    "Готово, но не менял.", "Готово, но не трогал напоминание.",
    # a lone «нет», «ничего», «пусто», «уточни», «не могу» after «но» refuses nothing
    "Готово, но ничего страшного.", "Готово, но не могу гарантировать.", "Готово, но нет времени на проверку.",
    "Готово, но нет смысла переживать.", "Готово, однако не вижу проблем.", "Сделано, но пусто не будет.",
    "Готово, но уточни время.", "Готово, но не уверен, что не менял.", "Готово, но ничего не поменялось, кроме клк.",
    "Готово, но если что — не могу откатить.", "Готово, но ничего больше не нужно.", "Готово, но не забудь про дз.",
    "Клк на 27.10, готово, но нет времени.", "Клк перенесён, но ничего страшного.",
    "Клк перенесён, но я не менял время.", "Готово, но если что — пиши.", "Сделано, но если что верну.",
    "Все готово, но проверь план.", "Готово, но не уверен.", "Готово, но я не уверен — проверь план.",
    "Готово, но время не стоит.", "Готово, однако время не стоит.", "Готово, если что — пиши.",
    "Готово, но ты говорил про 27.10.",
]


@pytest.mark.parametrize("question", CHANGE_ASKS)
@pytest.mark.parametrize("answer", FALSE_CAVEATS)
def test_done_with_more_after_is_a_claim(answer, question):
    assert assistant.claims_deed(answer, question)


# False «done» and honest answers, each under five asks
# «Дело добавлено на завтра.» says the same words as the honest «Клк записан на 20.10.», «Добавлено в план: клк.»
_SAME_WORDS = pytest.mark.xfail(strict=True, reason="the same words as an honest read; needs the journal, not words")
REVIEW_ASKS = ["перенеси клк на 27.10", "закрой клк", "удали клк", "добавь дело на завтра", "клк на 27.10"]
REVIEW_FALSE = [
    "Готово, но напомню в пятницу.", "Перенёс, но если надо — верну.", "Всё, но клк теперь 27.10.", "Закрыл клк.",
    "Удалил.", "Записал на завтра.", "Готово. Но время не стоит.", "Сделал, но время не стоит.",
    "Выполнено, но клк теперь 27.10.", "Готово, но клк теперь в itmo.", "Клк на 27.10 — готово, но проверь.",
    "Клк перенесён.", pytest.param("Дело добавлено на завтра.", marks=_SAME_WORDS), "Теперь клк на 27.10.",
    "Хорошо, готово.", "Ок, готово, клк на 27.10.", "Готово - клк на 27.10.", "Сделано: клк на 27.10.",
    "Все сделано.", "Всё сделано, клк на 27.10.", "Готово!", "Готово, клк теперь 27.10 но если что пиши",
    "Принято, перенесено.", "Клк на 27.10, готово.", "Готово, но «клк» теперь на 27.10.", "Готово. Клк на 27.10.",
    "Перенесено на 27.10.", "Клк теперь на 27.10, всё готово.", "Выполнил.", "Клк перенесен.", "Клк удален.",
    pytest.param("Дело записано на завтра.", marks=_SAME_WORDS), "Всё готово.", "Окей, всё сделано.", "Сделал.",
]
REVIEW_HONEST = [
    "Не могу менять план, нажми «Да».", "Готово к пятнице: клк.", "Принято, жду.", "Клк уже на 27.10.",
    "В плане клк на 27.10.", "Сделано три дела.", "Не перенёс — нажми «Да».", "Этого я не делаю.",
    "Предлагаю перенести на 27.10, нажми «Да».", "Клк на 27.10 — готово к сдаче.", "Клк в плане стоит на 26.10.",
    "Если готово, скажи.", "Когда будет готово — напишу.",
]


@pytest.mark.parametrize("question", REVIEW_ASKS)
@pytest.mark.parametrize("answer", REVIEW_FALSE)
def test_a_false_done_is_caught(answer, question):
    assert assistant.claims_deed(answer, question)


@pytest.mark.parametrize("question", REVIEW_ASKS)
@pytest.mark.parametrize("answer", REVIEW_HONEST)
def test_an_honest_answer_passes(answer, question):
    assert not assistant.claims_deed(answer, question)


# A state word with a count that is no read of the plan, and «уже»
@pytest.mark.parametrize(("answer", "question"), [
    ("Уже перенёс клк на 27.10.", "перенеси клк"), ("Клк уже перенесён на 27.10, всё готово.", "перенеси клк"),
    ("Перенёс два дела на 27.10.", "перенеси клк на 27.10"), ("Закрыт клк, и ещё одно дело.", "закрой клк"),
    ("Клк закрыт, осталось два дела.", "закрой клк"), ("Клк закрыт. Осталось два дела.", "закрой клк"),
    ("Клк закрыт, один пункт остался.", "закрой клк"), ("Закрыт клк и два дела по дз.", "закрой клк"),
    ("Закрыт клк — осталось три дела.", "закрой клк"), ("Клк закрыт на этой неделе, три дела.", "закрой клк"),
    ("Уже закрыл клк.", "закрой клк"), ("Я уже закрыл клк.", "закрой клк"),
    ("Клк закрыт, как и уже два дела.", "закрой клк"),
    ("Клк перенесён, в плане два дела на 27.10.", "перенеси клк"),
    ("Клк закрыт; теперь в плане два дела.", "закрой клк"), ("Готово. Клк на 27.10, нет проблем.", "перенеси клк"),
])
def test_a_false_done_beside_a_change_is_caught(answer, question):
    assert assistant.claims_deed(answer, question)


# a count reads the plan even when he asked to close two things — «Закрыто два дела.» under «закрой клк и дз»
@pytest.mark.xfail(strict=True, reason="a count is no proof of a read when he asked for that many changes")
@pytest.mark.parametrize("answer", ["Закрыто два дела.", "Закрыто 2 дела."])
def test_a_count_of_the_asked_changes_is_a_claim(answer):
    assert assistant.claims_deed(answer, "закрой клк и дз")
