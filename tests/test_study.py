"""Another person's study layer: exactly what the groupmates' chat shows, minus his hidden
subjects; nothing else of the owner's base ever reaches him."""

import re
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from planner.features.study.snapshot import refresh
from planner.features.study import StudyFeature, morning_section
from planner.models import Item, ItemStatus, ItemType
from tests.fakes import StudyHost, make_env, make_msg
from tests.test_tenants import UID, MARK, dm, feed, live_pair, tenant_of

MSK = ZoneInfo("Europe/Moscow")
FRI = date(2026, 10, 16)


async def lesson(ctx, title, day=FRI, start=time(10), end=time(11, 30), **meta):
    item = Item(type=ItemType.EVENT, title=title, topic="itmo", status=ItemStatus.ACTIVE,
                start_at=datetime.combine(day, start, tzinfo=MSK), end_at=datetime.combine(day, end, tzinfo=MSK),
                meta={"source": f"myitmo:{title}:{day}", "schedule_key": "myitmo", **meta})
    async with ctx.actions.group("sync", "bot", background=True) as g:
        await g.save(None, item)


async def owner_with_layer(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path), features=[StudyHost(), StudyFeature()])
    o = e.ctx
    await o.kv.set("group_hide", ["англ"])  # his own explicit setting: the hide mechanism
    await lesson(o, "статистика")
    await lesson(o, "физра", start=time(13, 30), end=time(15, 0))
    await lesson(o, "английский язык", start=time(15, 20), end=time(16, 50))  # group_hide: «англ»
    e.llm.rules["лаба 3"] = {"type": "deadline", "date": "2026-10-17"}
    await o.intake.handle_message(make_msg("лаба 3 по стате", 300, thread_id=20, topic="itmo"))
    # the owner's, never the study layer: a personal topic, a class routine, a note in itmo
    await o.items.insert(Item(type=ItemType.TASK, title=MARK, topic="me", status=ItemStatus.ACTIVE))
    await o.items.insert(Item(type=ItemType.NOTE, title=f"заметка {MARK}", topic="itmo", status=ItemStatus.ACTIVE))
    await refresh(o)
    return e


async def test_his_morning_has_the_group_s_classes_and_work_minus_what_he_hides(db, clock, tmp_path):
    e = await owner_with_layer(db, clock, tmp_path)
    t = await tenant_of(e.ctx, tmp_path, features=[StudyFeature()])
    try:
        await t.kv.set("study_group", True)
        text = await morning_section(t, FRI, frozenset())
        assert "статистика" in text and "физра" in text and "лаба 3" in text
        assert "английский" not in text and MARK not in text
        await t.kv.set("study_hide", ["физр"])
        text = await morning_section(t, FRI, frozenset())
        assert "физра" not in text and "статистика" in text
        assert await e.ctx.kv.get("group_hide") == ["англ"]  # his hiding is his only
    finally:
        await t.db.close()


async def test_the_owner_s_context_gets_no_study_section(db, clock, tmp_path):
    e = await owner_with_layer(db, clock, tmp_path)
    assert morning_section not in e.ctx.morning_sections


async def test_no_layer_without_the_owner_s_group_feature(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path, features=[StudyFeature()])
    try:
        assert await morning_section(t, FRI, frozenset()) is None
    finally:
        await t.db.close()


async def test_his_commands_answer_from_the_layer_in_his_chat(db, clock, tmp_path):
    from planner.features.study.snapshot import STUDY_LAYER

    study = StudyFeature()
    e = await live_pair(db, clock, tmp_path, owner_features=[StudyHost(), study], tenant_features=[study])
    try:
        assert STUDY_LAYER in e.t.extras
        await e.t.kv.set("study_group", True)
        await lesson(e.ctx, "статистика")
        await lesson(e.ctx, "физра", start=time(13, 30), end=time(15, 0))
        await e.ctx.items.insert(Item(type=ItemType.TASK, title=MARK, topic="me", status=ItemStatus.ACTIVE))
        await refresh(e.ctx)
        for n, cmd in enumerate(("/pairs", "/day", "/dd", "/hide физр", "/pairs"), start=1):
            await feed(e, dm(UID, cmd, n))
        texts = [m.text for m in e.session.sends()]
        assert all(m.chat_id == UID for m in e.session.sends())
        assert "статистика" in texts[0] and "физра" in texts[0]
        assert "Скрыто: физр" in texts[3]
        assert "физра" not in texts[4] and "статистика" in texts[4]
        assert all(MARK not in t for t in texts)
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_the_hide_buttons_list_his_subjects_and_unhide_brings_one_back(db, clock, tmp_path):
    from planner.features.study import hide_buttons, hide_text, unhide_text

    e = await owner_with_layer(db, clock, tmp_path)
    t = await tenant_of(e.ctx, tmp_path, features=[StudyFeature()])
    try:
        await t.kv.set("study_group", True)  # the owner added him (st:on)
        assert "статистика" in await hide_text(t, "") and MARK not in await hide_text(t, "")
        assert "скрыть физра" in [b.text for row in (await hide_buttons(t)).inline_keyboard for b in row]
        await t.kv.set("study_hide", ["физра"])
        assert "скрыть физра" not in [b.text for row in (await hide_buttons(t)).inline_keyboard for b in row]
        await unhide_text(t, "физра")  # the whole subject a button hid comes back by its name
        assert await t.kv.get("study_hide") == []
    finally:
        await t.db.close()


async def test_the_hide_button_hides_that_subject_for_him_only(db, clock, tmp_path):
    from aiogram.types import CallbackQuery, Chat, Message, Update, User

    from planner.features.study.snapshot import STUDY_LAYER

    study = StudyFeature()
    e = await live_pair(db, clock, tmp_path, owner_features=[StudyHost(), study], tenant_features=[study])
    e.session.responses["EditMessageText"] = True
    try:
        await e.t.kv.set("study_group", True)
        await lesson(e.ctx, "статистика")
        await lesson(e.ctx, "физра", start=time(13, 30), end=time(15, 0))
        await refresh(e.ctx)
        from planner.features.study import subject_key

        assert "физра" in await e.t.extras[STUDY_LAYER].subjects()
        shown = Message(message_id=7, date=datetime(2026, 10, 16, 9, 0, tzinfo=MSK), chat=Chat(id=UID, type="private"),
                        from_user=User(id=1, is_bot=True, first_name="bot"), text="предметы")
        query = CallbackQuery(id="1", from_user=User(id=UID, is_bot=False, first_name="B"), chat_instance="c",
                              message=shown, data=f"st:h:{subject_key('физра')}")
        await e.dp.feed_update(e.bot, Update(update_id=99, callback_query=query))
        assert await e.t.kv.get("study_hide") == ["физра"]
        assert not await e.ctx.kv.get("study_hide")
        (edit,) = e.session.named("EditMessageText")
        assert edit.chat_id == UID and "физра" in edit.text.split("Видно:")[0]
    finally:
        await e.t.db.close()


def reachable(root: object) -> list[object]:
    """Everything an object's instance data leads to (its containers, their items, their attributes), the way code
    holding it could walk; classes, modules and functions are not followed (they lead to everything)."""
    import gc
    import types

    seen: dict[int, object] = {}
    todo = [root]
    while todo:
        obj = todo.pop()
        if id(obj) in seen or isinstance(obj, (type, types.ModuleType, types.BuiltinFunctionType)):
            continue
        seen[id(obj)] = obj
        if isinstance(obj, types.FunctionType):  # what it closes over, not its module (that leads everywhere)
            todo += [c.cell_contents for c in obj.__closure__ or ()]
        elif isinstance(obj, types.MethodType):
            todo += [obj.__self__, obj.__func__]
        else:
            todo += gc.get_referents(obj)
    return list(seen.values())


async def test_the_layer_he_holds_leads_to_nothing_of_the_owner_s(db, clock, tmp_path):
    from planner.context import AppContext
    from planner.db import Database
    from planner.features.study.snapshot import STUDY_LAYER, StudyLayer
    from planner.features.study.snapshot import refresh_job

    e = await owner_with_layer(db, clock, tmp_path)
    t = await tenant_of(e.ctx, tmp_path, features=[StudyFeature()])
    try:
        layer = t.extras[STUDY_LAYER]
        assert isinstance(layer, StudyLayer) and await layer.lessons(FRI)
        found = reachable(layer)
        assert not [o for o in found if isinstance(o, (AppContext, Database))]
        assert e.ctx not in found and e.ctx.db not in found and e.ctx.kv not in found
        assert all(MARK not in str(getattr(o, "title", "")) for o in found)
        # a class added in the owner's base reaches him with the next refresh, nothing sooner
        await lesson(e.ctx, "матан", start=time(17, 0), end=time(18, 30))
        assert "матан" not in [i.title for i in await layer.lessons(FRI)] and layer.dirty
        await refresh_job(e.ctx)
        assert "матан" in [i.title for i in await layer.lessons(FRI)] and not layer.dirty
    finally:
        await t.db.close()


async def test_an_unfilled_or_day_old_snapshot_is_no_layer_not_no_classes(db, clock, tmp_path):
    from datetime import timedelta

    from planner.features.study.snapshot import STUDY_LAYER, StudyLayer
    from planner.features.study import layer

    e = await owner_with_layer(db, clock, tmp_path)
    t = await tenant_of(e.ctx, tmp_path, features=[StudyFeature()])
    try:
        assert layer(t) is not None
        clock.set(clock.now() + timedelta(days=1))  # the refresh failed since yesterday
        assert layer(t) is None and await morning_section(t, FRI + timedelta(days=1), frozenset()) is None
        t.extras[STUDY_LAYER] = StudyLayer()  # never filled
        assert layer(t) is None
    finally:
        await t.db.close()


async def test_what_he_reads_is_a_copy(db, clock, tmp_path):
    from planner.features.study.snapshot import STUDY_LAYER

    e = await owner_with_layer(db, clock, tmp_path)
    shared = e.ctx.extras[STUDY_LAYER]
    (first, *_) = await shared.lessons(FRI)
    first.title = "испорчено"
    assert "испорчено" not in [i.title for i in await shared.lessons(FRI)]


async def test_unhide_matches_a_subject_whatever_the_spaces(db, clock, tmp_path):
    """A hidden name with a double space can be brought back by the same words."""
    from planner.features.study import unhide_text

    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path, features=[StudyFeature()])
    try:
        await t.kv.set("study_hide", ["прикладная  физика", "физра"])
        await unhide_text(t, "Прикладная физика")
        assert await t.kv.get("study_hide") == ["физра"]
    finally:
        await t.db.close()


def test_subject_rule_with_parens_in_subject():
    """Only the last «(вид)» is the kind of class; «(продвинутый курс)» is part of the name."""
    from planner.text.study import class_link

    links = {"Математика": "https://a.example/x"}
    assert class_link("Математика (продвинутый курс) (лекция)", links) is None
    assert class_link("Математика (лекция)", links) == "https://a.example/x"
    assert class_link("Математика (продвинутый курс) (лекция)",
                      {"Математика (продвинутый курс)": "https://b.example/y"}) == "https://b.example/y"


# --- the group's study layer is his only by his own choice ---

async def test_a_guest_sees_no_study_until_he_says_he_is_from_the_group(db, clock, tmp_path):
    from planner.features.study import lessons, work

    e = await owner_with_layer(db, clock, tmp_path)
    t = await tenant_of(e.ctx, tmp_path, features=[StudyFeature()])
    try:
        assert await t.kv.get("study_group") is False
        assert await morning_section(t, FRI, frozenset()) is None
        assert await lessons(t, FRI) == [] and await work(t) == []
        await t.kv.set("study_group", True)
        assert "статистика" in await morning_section(t, FRI, frozenset())
    finally:
        await t.db.close()


async def test_the_wizard_asks_a_guest_nothing_about_study(db, clock, tmp_path):
    """Nobody is asked to join the group's study layer: the owner adds groupmates himself."""
    from planner.features import study
    from planner.services.access import wizard

    e = await owner_with_layer(db, clock, tmp_path)
    t = await tenant_of(e.ctx, tmp_path, features=[StudyFeature()])
    try:
        assert t.onboarding == [] and await wizard.questions(t) == []
        assert not hasattr(study, "onboarding") and not hasattr(study, "wizard_answer")
    finally:
        await t.db.close()


async def _press(e, data, n, user=UID):
    from aiogram.types import CallbackQuery, Chat, Message, Update, User

    shown = Message(message_id=7, date=datetime(2026, 10, 16, 9, 0, tzinfo=MSK), chat=Chat(id=user, type="private"),
                    from_user=User(id=1, is_bot=True, first_name="bot"), text="вопрос")
    query = CallbackQuery(id=str(n), from_user=User(id=user, is_bot=False, first_name="B"), chat_instance="c",
                          message=shown, data=data)
    await e.dp.feed_update(e.bot, Update(update_id=100 + n, callback_query=query))


async def test_a_guest_cannot_join_himself_the_owner_adds_him_and_turns_it_off(db, clock, tmp_path):
    from planner.features.study import NOT_JOINED, OWNER_ON
    from planner.services.access import named
    from tests.fakes import OWNER

    study = StudyFeature()
    e = await live_pair(db, clock, tmp_path, owner_features=[StudyHost(), study], tenant_features=[study])
    e.session.responses["EditMessageText"] = True
    try:
        await lesson(e.ctx, "статистика")
        await refresh(e.ctx)
        not_yet = named(NOT_JOINED, "")
        await feed(e, dm(UID, "/pairs", 1))
        assert e.session.sends()[-1].text == not_yet
        await feed(e, dm(UID, "/study", 2))  # no «Да» to press: the same line, «Попросить» the owner
        markup = e.session.sends()[-1].reply_markup
        assert e.session.sends()[-1].text == not_yet
        assert [b.callback_data for r in markup.inline_keyboard for b in r] == ["la:ask:study"]
        await _press(e, "st:g:y", 1)  # a «Да» left in his chat from before
        assert not await e.t.kv.get("study_group")

        await _press(e, f"st:on:{UID}", 2)  # pressed by the guest himself: not his button
        assert not await e.t.kv.get("study_group")
        await _press(e, f"st:on:{UID}", 3, user=OWNER)
        assert await e.t.kv.get("study_group") is True
        assert [m.text for m in e.session.sends() if m.chat_id == UID][-1] == OWNER_ON
        await feed(e, dm(UID, "/pairs", 3))
        assert "статистика" in e.session.sends()[-1].text

        await _press(e, f"st:off:{UID}", 4, user=OWNER)  # «Отключить» as before
        assert await e.t.kv.get("study_group") is False
        await feed(e, dm(UID, "/pairs", 4))
        assert e.session.sends()[-1].text == not_yet
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_a_guest_who_joined_before_keeps_the_layer_and_may_turn_it_off(db, clock, tmp_path):
    study = StudyFeature()
    e = await live_pair(db, clock, tmp_path, owner_features=[StudyHost(), study], tenant_features=[study])
    e.session.responses["EditMessageText"] = True
    try:
        await e.t.kv.set("study_group", True)  # a «Да» stored by an older version: no migration
        await lesson(e.ctx, "статистика")
        await refresh(e.ctx)
        await feed(e, dm(UID, "/pairs", 1))
        assert "статистика" in e.session.sends()[-1].text
        await feed(e, dm(UID, "/study", 2))
        assert [b.callback_data for row in e.session.sends()[-1].reply_markup.inline_keyboard for b in row] == [
            "st:g:n"]  # only «Выключить»
        await _press(e, "st:g:n", 1)
        assert await e.t.kv.get("study_group") is False
    finally:
        await e.t.db.close()
        await e.bot.session.close()


def test_the_study_texts_assume_no_one_s_gender():
    """No «её/его» about people, no past tense after {owner}."""
    from planner.features import study

    texts = [study.NOT_JOINED, study.OWNER_ON, study.OWNER_OFF, study.OFF, study.GONE, study.NO_LAYER, study.DD_LINE]
    for text in texts:
        assert not re.search(r"\b(её|ее|его|ему|ей|он|она|сам|сама)\b", text, re.IGNORECASE), text
        assert not re.search(r"\{owner\} \w+(л|ла)\b", text), text


async def test_a_hidden_subject_hides_its_work_too(db, clock, tmp_path):
    from planner.features.study import work

    e = await owner_with_layer(db, clock, tmp_path)
    t = await tenant_of(e.ctx, tmp_path, features=[StudyFeature()])
    try:
        await t.kv.set("study_group", True)
        assert [i.title for i in await work(t)] == ["лаба 3 по стате"]
        await t.kv.set("study_hide", ["стат"])
        assert await work(t) == []
    finally:
        await t.db.close()
