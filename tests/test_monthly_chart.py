"""The month picture draws on invented data into a 1024x1280 PNG and survives thin data."""

import math
from typing import Any

from planner.features.proactive.monthly_chart import ChartData, render
from tests.test_charts import png_size


def data(**kw: Any) -> ChartData:
    days = 30
    base: dict[str, Any] = dict(
        year=2026, month=11, title="Ноябрь 2026", tiles=[("48", "закрыто пунктов"), ("71%", "плана закрыто")],
        done=[(i * 7) % 4 for i in range(days)], total=[4] * days, best_day=3, trainings=[2, 3, 1, 4, 0],
        training_target=3, mood=[(i % 5) + 1 for i in range(days)], week_labels=["02.11", "09.11", "16.11"],
        portfolio=[(i + 1, math.sin(i / 4) * 3) for i in range(days)],
        imoex=[(i + 1, math.cos(i / 5) * 2 - 2) for i in range(days)])
    base.update(kw)
    return ChartData(**base)


def test_render_gives_a_png_of_the_right_size():
    assert png_size(render(data())) == (1024, 1280)


def test_thin_data_does_not_break_the_render():
    thin = data(done=[0] * 30, total=[0] * 30, best_day=None, trainings=[], training_target=None, mood=[],
                portfolio=[], imoex=[], week_labels=[], tiles=[])
    assert png_size(render(thin)) == (1024, 1280)


def test_a_single_series_is_drawn_as_before():
    assert png_size(render(data(portfolio=[]))) == (1024, 1280)
    assert png_size(render(data(imoex=[]))) == (1024, 1280)


def test_four_tiles_and_close_line_ends_render():
    four = data(tiles=[("48", "закрыто"), ("71%", "плана"), ("9", "тренировок"), ("31", "в октябре")],
                portfolio=[(i + 1, i / 10) for i in range(30)], imoex=[(i + 1, i / 10 + .01) for i in range(30)])
    assert png_size(render(four)) == (1024, 1280)
