"""InFlight.run nested in the same task (InFlightMiddleware, then AccessMiddleware's person.inflight.run): the inner
run must not take the task out of the main registry while the outer still runs."""

from __future__ import annotations

import asyncio

from planner.lifecycle import InFlight


async def test_a_nested_run_keeps_the_task_in_the_main_registry_until_the_outer_ends():
    main = InFlight()
    person = main.child()
    seen: dict[str, bool] = {}

    async def inner() -> None:
        me = asyncio.current_task()
        seen["inner_main"], seen["inner_person"] = me in main, me in person

    async def outer() -> None:
        me = asyncio.current_task()
        await person.run(inner())
        seen["after_main"], seen["after_person"] = me in main, me in person

    task = asyncio.ensure_future(main.run(outer()))
    await task
    assert seen == {"inner_main": True, "inner_person": True, "after_main": True, "after_person": False}
    assert len(main) == 0 and len(person) == 0


async def test_others_is_every_registered_task_but_the_given_one():
    reg = InFlight()
    gate = asyncio.Event()

    async def hold() -> None:
        await gate.wait()

    a = asyncio.ensure_future(reg.run(hold()))
    b = asyncio.ensure_future(reg.run(hold()))
    await asyncio.sleep(0)
    assert reg.others(a) == {b} and reg.others(None) == {a, b}
    gate.set()
    await asyncio.gather(a, b)
    assert reg.others(None) == set()
