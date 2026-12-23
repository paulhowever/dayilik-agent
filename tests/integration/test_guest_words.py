"""A guest's texts carry none of the owner's words: no
subject of his («вычгем»), no gym, no «бот» topic, no summary or topics, no evening «Сделано» a guest never gets. The
owner's texts are the ones they were.

A guest here is built the way app.py builds one (test_guest_edges.guest_live): his own base and scripted model."""

import re

from planner.features import load_features
from tests.integration.harness import ITMO, news, private, says
from tests.integration.test_guest_dm import guest_of
from tests.integration.test_guest_edges import UID, say_as

SEED_WORDS = re.compile(r"вычгем|музей|истмуз|теорвер|стат[аеуы]\b|(?<![а-яё])зал(?:а|у|ом|е|ы)?(?![а-яё])|"
                         r"«бот»|топик|закреп|summary|вечером|«Сделано»", re.I)


async def test_his_texts_name_none_of_the_owners(make_live, tmp_path):
    live, guest = await guest_of(make_live, tmp_path, joined=True)
    gpt = live.guest_gpt[UID]
    said: list[str] = []

    async def told(text: str, **kw) -> str:
        mark = live.api.mark()
        await say_as(live, UID, text, **kw)
        (reply,) = live.api.texts(chat=UID, since=mark)
        said.append(reply)
        return reply

    assert await told("/memory") == (
        "Пока ничего не запоминал. Напиши мне, например: «запомни: по средам я занят до 19».\n\n"
        "👀 <b>Кто заглядывал</b> за 90 дней: никто.")

    gpt.llm.rules = {"ммм": None}  # the parse finds no deed in the line the chat model gave
    gpt.on("assistant", news("ммм"))
    assert await told("ммм") == ("Не понял, что записать в план. Напиши дело одной строкой, например «сдать отчёт до "
                                 "24.11».")
    gpt.llm.rules = {}

    assert await told("/glossary", reply_to=9001) == "В этом сообщении нет строк вида «др = день рождения»."
    lines = live.message("др = день рождения", chat=private(UID), thread=None, user=UID, msg_id=9002)
    assert await told("/glossary", reply_to=lines) == (
        "Словарь обновлён: 1 шт. Поменять — пришли новый список и ответь на него /glossary.")
    assert (await guest.glossary.all())["др"] == "день рождения"

    # a topic he does not have, as a reply under a receipt: what he has, in plain words
    gpt.on("assistant", news("отчёт до 20.10"))
    await say_as(live, UID, "отчёт до 20.10")
    receipt = live.api.msg_id(live.last_send())
    assert await told("в спорт", reply_to=receipt) == (
        "Такой темы у тебя нет: кроме общего плана — только itmo (учёба группы). Снять дату — ответь «без даты».")

    gpt.on("assistant", says("Предлагаю закрыть.", action="done", action_arg="курсовая"))
    assert (await told("сдал курсовую")).split("\n\n")[0] == (
        "Не нашёл в плане «курсовая». Напиши, как дело названо в плане.")

    whoami = await told("/whoami")
    assert f"chat_id: <code>{UID}</code>" in whoami and "роль" not in whoami

    assert [SEED_WORDS.findall(t) for t in said] == [[]] * len(said), said


async def test_the_owners_texts_are_as_they_were(make_live):
    live = await make_live(features=load_features())

    async def told(text: str, **kw) -> str:
        mark = live.api.mark()
        await live.say(text, **kw)
        (reply,) = live.api.texts(since=mark)
        return reply

    assert await told("/memory") == "Пока ничего не запоминал. Напиши в «бот», например: «запомни: зал теперь вт и чт»."
    live.llm.rules = {"ммм": None}
    live.gpt.on("assistant", news("ммм"))
    assert await told("ммм") == ("Не понял, что записать в план. Напиши дело одной строкой, например «дз вычгем до "
                                 "24.11».")
    live.llm.rules = {}
    assert await told("/glossary", reply_to=9001) == (
        "В этом сообщении нет строк вида «вычгем = вычислительная геометрия».")
    lines = live.message("кк = коллоквиум", msg_id=9002)
    assert await told("/glossary", reply_to=lines) == "Словарь обновлён: 1 шт. Правки этого сообщения тоже подхвачу."
    live.gpt.on("assistant", says("Предлагаю закрыть.", action="done", action_arg="курсовая"))
    assert await told("сдал курсовую") == (
        "Не нашёл в плане «курсовая». Напиши, как дело названо в плане, или закрой его вечером кнопкой «Сделано».")
    whoami = await told("/whoami", thread=ITMO)
    assert "роль топика: itmo" in whoami
