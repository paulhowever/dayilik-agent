"""A guest on the model's limits: his deed is kept as is, undated, with a receipt
that says why and «Не то»; a question is not kept and says when to ask again; no /status, which is the owner's.

His model here carries the ceilings app.py gives a guest (planner/tenants.tenant_llm: his day and month, everyone's
day together), over the scripted provider; the tokens already spent are rows of his own base (and of the other
guests' for the shared ceiling), as the provider's usage would have written them."""

from datetime import timedelta

from planner.llm.base import PoolExhausted
from planner.services import hints
from planner.services.hints import FIRST_RECEIPT, UNDATED
from planner.tenants import DAILY_TOKENS, MONTHLY_TOKENS, TENANT_MODEL, tenant_llm
from tests.integration.harness import Live, buttons, news, private, says
from tests.integration.test_guest_down import a_guest
from tests.integration.test_guest_edges import UID, admit, say_as

DAY = "На сегодня лимит модели всё: записал как есть, без даты и разбора."
MONTH = "Лимит модели на этот месяц всё: записал как есть, без даты и разбора."
POOLS = "Модель сейчас недоступна: записал как есть, без даты и разбора."
ASK_TOMORROW = "На сегодня лимит модели всё: ответить сейчас не могу, спроси завтра."
ASK_NEXT_MONTH = "Лимит модели на этот месяц всё: ответить сейчас не могу, спроси в следующем месяце."
OTHERS = (5550002, 5550003, 5550004)


def with_ceilings(live: Live, guest) -> None:
    """His scripted model gets the ceilings tenant_llm gives a guest (the shared one counts every guest's base)."""
    real = tenant_llm(live.ctx, guest.usage, UID, group_today=live.ctx.tenants.tokens_today,
                     on_tokens=live.ctx.tenants.note_tokens)
    live.guest_gpt[UID].llm.limits = real.limits


async def spent(ctx, tokens: int, *, day=None) -> None:
    await ctx.usage.add_tokens(day or ctx.clock.today(), TENANT_MODEL, tokens, 0, task="assistant")


async def kept_as_is(live: Live, guest, text: str, msg_id: int):
    """His message on a limit: the receipt (exactly one message, a reply to his) and the item it says it kept."""
    mark = live.api.mark()
    await say_as(live, UID, text, msg_id=msg_id)
    (receipt,) = live.api.sends(chat=UID, since=mark)
    assert receipt.reply_parameters is not None and receipt.reply_parameters.message_id == msg_id
    (item,) = await guest.items.by_source(UID, msg_id)
    assert item.title == text and item.start_at is None and item.is_open and item.meta.get("fallback")
    return receipt, item


def not_that(receipt) -> None:
    (button,) = [b for row in receipt.reply_markup.inline_keyboard for b in row]
    assert button.text == "✖ Не то" and button.callback_data.endswith(":undo")


async def test_his_day_limit_keeps_the_deed_as_is_with_not_that(make_live, tmp_path, monkeypatch):
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    with_ceilings(live, guest)
    await spent(guest, DAILY_TOKENS)

    receipt, item = await kept_as_is(live, guest, "забрать посылку на почте", 600)
    assert receipt.text == f"{DAY}\n📌 как есть: «забрать посылку на почте»\n\n{UNDATED}"  # undated: that line first
    not_that(receipt)
    assert gpt.llm.requests == [] and live.gpt.asked() == []  # nothing reached the provider, his or the owner's

    # «Не то» takes it back, as under any receipt
    await live.press(buttons(receipt)[0], under=live.api.msg_id(receipt), chat=private(UID), thread=None, user=UID)
    gone = await guest.items.get(item.id)
    assert gone is None or not gone.is_open


async def test_the_shared_ceiling_and_dry_pools_say_so_without_status(make_live, tmp_path, monkeypatch):
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    with_ceilings(live, guest)
    for uid in OTHERS:  # three other guests spent their days: everyone's but the owner's is at the ceiling
        await spent(await admit(live, uid), DAILY_TOKENS)
    await live.ctx.kv.set("max_users", 3)  # the ceiling is 40k × the places: 120k (set after the admissions)
    assert await live.ctx.tenants.tokens_today() == 3 * DAILY_TOKENS
    mark = live.api.mark()

    receipt, _ = await kept_as_is(live, guest, "забрать посылку на почте", 601)
    assert receipt.text.startswith(f"{DAY}\n📌 как есть: «забрать посылку на почте»")
    not_that(receipt)
    question = await asked(live, "что у меня завтра?", 602)
    assert question.split("\n\n")[0] == ASK_TOMORROW and await guest.items.by_source(UID, 602) == []

    # the provider's pools are dry: the same receipt, its own reason. More places lift the shared ceiling (a guest
    # who leaves does not: his tokens stay in the day)
    await live.ctx.kv.set("max_users", 10)
    gpt.llm.fail = PoolExhausted("402")
    before = len(gpt.asked())
    receipt, _ = await kept_as_is(live, guest, "купить хлеб", 603)
    assert receipt.text == f"{POOLS}\n📌 как есть: «купить хлеб»\n\n{FIRST_RECEIPT}"  # «Не то» waited for it
    not_that(receipt)
    assert gpt.asked()[before:] == ["assistant"]  # no second call (the parse) that cannot succeed either

    assert not [t for t in live.api.texts(chat=UID, since=mark) if "/status" in t]
    assert live.gpt.asked() == []


async def test_the_month_limit_keeps_the_deed_as_it_says(make_live, tmp_path, monkeypatch):
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    with_ceilings(live, guest)
    await spent(guest, MONTHLY_TOKENS, day=live.clock.today().replace(day=1))  # the month, not today

    receipt, item = await kept_as_is(live, guest, "записаться к стоматологу", 610)
    assert receipt.text.startswith(f"{MONTH}\n📌 как есть: «записаться к стоматологу»")
    not_that(receipt)
    assert gpt.llm.requests == []
    # it is really kept: in his plan, and a reply with a day under the receipt dates it, without the model
    assert [i.title for i in await guest.items.open_items()] == ["записаться к стоматологу"]
    mark = live.api.mark()
    await say_as(live, UID, "пт", reply_to=live.api.msg_id(receipt))
    dated = await guest.items.get(item.id)
    assert dated is not None and dated.start_at is not None and dated.is_open
    (edit,) = live.api.edits(since=mark)
    assert gpt.llm.requests == [] and edit.chat_id == UID  # the receipt, and it shows the day he gave
    assert f"📌 как есть: «записаться к стоматологу» · пт {guest.clock.local(dated.start_at):%d.%m}" in edit.text


async def test_a_question_on_the_month_limit_says_next_month(make_live, tmp_path, monkeypatch):
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    with_ceilings(live, guest)
    await spent(guest, MONTHLY_TOKENS, day=live.clock.today().replace(day=1))
    assert await asked(live, "что завтра?", 615) == ASK_NEXT_MONTH  # not «чуть позже»: it lasts till the 1st
    assert await guest.items.open_items() == [] and gpt.llm.requests == []


async def asked(live: Live, text: str, msg_id: int) -> str:
    mark = live.api.mark()
    await say_as(live, UID, text, msg_id=msg_id)
    (reply,) = live.api.texts(chat=UID, since=mark)
    return reply


async def test_a_question_on_the_limit_is_not_kept_and_says_when_to_ask(make_live, tmp_path, monkeypatch):
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    with_ceilings(live, guest)
    await spent(guest, DAILY_TOKENS)

    for n, text in enumerate(["что завтра?", "что у меня на неделе?", "когда стоматолог?"], start=620):
        reply = await asked(live, text, n)
        assert reply.split("\n\n")[0] == ASK_TOMORROW, text
        assert "записал" not in reply and await guest.items.by_source(UID, n) == []
    assert await guest.items.open_items() == [] and gpt.llm.requests == []


async def test_the_limit_line_is_no_first_answer(make_live, tmp_path, monkeypatch):
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    with_ceilings(live, guest)
    await spent(guest, DAILY_TOKENS)
    assert await asked(live, "что завтра?", 630) == ASK_TOMORROW

    # the next day his first real answer carries the hint
    live.clock.set(live.clock.now().replace(day=live.clock.now().day + 1))
    gpt.on("assistant", says("завтра пусто"))
    assert await asked(live, "что завтра?", 631) == "завтра пусто\n\n" + hints.FIRST_ANSWER


async def test_a_question_or_chatter_without_a_question_mark_is_not_kept(make_live, tmp_path, monkeypatch):
    """«что у меня завтра» with no «?» is a question too, and «спасибо», «ок», «👍» are no deeds: each gets the limit
    line and nothing is kept; a deed that starts like a question («что-то купить …», «как минимум …») is kept."""
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    with_ceilings(live, guest)
    await spent(guest, DAILY_TOKENS)

    for n, text in enumerate(["что у меня завтра", "когда стоматолог", "есть ли дела в пт", "спасибо", "ок", "👍"],
                             start=640):
        reply = await asked(live, text, n)
        assert reply.split("\n\n")[0] == ASK_TOMORROW, text
        assert await guest.items.by_source(UID, n) == [], text
    assert await guest.items.open_items() == []

    for n, text in enumerate(["что-то купить к пятнице", "как минимум сдать отчёт"], start=650):
        receipt, _ = await kept_as_is(live, guest, text, n)
        assert receipt.text.startswith(f"{DAY}\n📌 как есть: «{text}»"), text
    assert gpt.llm.requests == [] and live.gpt.asked() == []


EDIT_DAY = ("Правку не разобрал — на сегодня лимит модели всё. Пункт прежний: поправь сообщение завтра или ответь на "
            "квитанцию датой или временем.")
EDIT_MONTH = ("Правку не разобрал — лимит модели на этот месяц всё. Пункт прежний: поправь сообщение в следующем "
              "месяце или ответь на квитанцию датой или временем.")
REPLY_DAY = "Не разобрал ответ — на сегодня лимит модели всё. Попробуй завтра."
REPLY_MONTH = "Не разобрал ответ — лимит модели на этот месяц всё. Попробуй в следующем месяце."


async def test_an_edit_and_a_receipt_reply_on_the_limit_say_why_and_when(make_live, tmp_path, monkeypatch):
    """An edit of a recorded message and a reply under its receipt need the model: on his limit they say which limit
    it is and when to try again, as the kept-as-is receipt does — not «модель сейчас не отвечает … чуть позже»."""
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    with_ceilings(live, guest)
    gpt.on("assistant", news("купить хлеб", topic="private"))
    bread = await say_as(live, UID, "купить хлеб", msg_id=660)
    receipt = live.api.msg_id(live.api.sends(chat=UID)[-1])
    gpt.on("assistant", news("купить сыр", topic="private"))
    cheese = await say_as(live, UID, "купить сыр", msg_id=661)
    cheese_receipt = live.api.msg_id(live.api.sends(chat=UID)[-1])

    paid = len(gpt.llm.requests)
    await spent(guest, DAILY_TOKENS)
    mark = live.api.mark()
    await live.edit(bread, "купить хлеб и молоко")
    assert live.api.texts(chat=UID, since=mark) == [EDIT_DAY]
    mark = live.api.mark()
    await say_as(live, UID, "и ещё молока", reply_to=receipt, msg_id=662)
    assert live.api.texts(chat=UID, since=mark) == [REPLY_DAY]

    live.clock.set(live.clock.now() + timedelta(days=1))  # a new day, and the month spent: the month's line
    await spent(guest, MONTHLY_TOKENS, day=live.clock.today().replace(day=1))
    mark = live.api.mark()
    await live.edit(cheese, "купить сыр и масло")
    assert live.api.texts(chat=UID, since=mark) == [EDIT_MONTH]
    mark = live.api.mark()
    await say_as(live, UID, "и ещё масла", reply_to=cheese_receipt, msg_id=663)
    assert live.api.texts(chat=UID, since=mark) == [REPLY_MONTH]
    assert [i.title for i in await guest.items.open_items()] == ["купить хлеб", "купить сыр"]
    assert len(gpt.llm.requests) == paid  # nothing after the two news reached the provider
