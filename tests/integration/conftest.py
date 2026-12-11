from __future__ import annotations

import pytest

from tests.fakes import live_env
from tests.integration.harness import Live


@pytest.fixture
async def make_live(db, clock, tmp_path):
    """make_live(features=[...], **settings) -> Live: the prod wiring, the owner's live defaults, his silent mode
    (a receipt, not a card). The bot's session is closed after the test."""
    made: list[Live] = []

    async def make(*, features=None, **settings) -> Live:
        settings.setdefault("data_dir", str(tmp_path))
        env = await live_env(db, clock, features=features or [], **settings)
        live = Live(env)
        made.append(live)
        return live

    yield make
    for live in made:
        scheduler = getattr(live.ctx, "scheduler", None)
        if scheduler is not None:
            scheduler.shutdown()
        if live.ctx.tenants is not None:
            await live.ctx.tenants.close()
        if live.ctx.access is not None:
            await live.ctx.access.repo.db.close()
        await live.bot.session.close()
