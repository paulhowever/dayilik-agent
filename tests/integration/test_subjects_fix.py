"""/subjects fix through the live dispatcher: the report first, «Да» fixes all
of them in one journal group, a second run has nothing to change."""

from datetime import datetime
from zoneinfo import ZoneInfo

from planner.features.links import LinksFeature
from planner.models import Item, ItemStatus, ItemType
from planner.services.chat_actions import subjects_fix
from tests.integration.harness import buttons

MSK = ZoneInfo("Europe/Moscow")
STAT = "Математическая статистика"


async def test_the_report_then_yes_then_nothing_to_change(make_live):
    live = await make_live(features=[LinksFeature()])
    items = live.ctx.items
    await items.insert(Item(type=ItemType.EVENT, title=f"{STAT} (практика)", topic="itmo", status=ItemStatus.ACTIVE,
                            start_at=datetime(2026, 10, 22, 10, 0, tzinfo=MSK), meta={"source": "myitmo:1:x"}))
    stata = await items.insert(Item(type=ItemType.TASK, title="стату деф", topic="itmo", status=ItemStatus.ACTIVE,
                                    subject="стата"))

    await live.say("/subjects")
    assert live.last_send().text.startswith("<b>Предметы семестра</b>\n<b>стата</b> — " + STAT)

    await live.say("/subjects fix")
    report = live.last_send()
    assert report.text.splitlines()[1] == "Поменяю 1: «стату деф» → стата"
    yes = next(b for b in buttons(report) if b.endswith(":y"))
    await live.press(yes, under=live.api.msg_id(report), text=report.text)
    assert (await items.get(stata.id)).subject == STAT

    await live.say("/subjects fix")
    assert live.last_send().text == subjects_fix.NOTHING
    assert not buttons(live.last_send())
