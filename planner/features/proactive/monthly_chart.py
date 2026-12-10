"""The monthly digest picture: header with three numbers, a GitHub-style calendar of closed plan lines, trainings
by week, mood and the portfolio (or IMOEX) through the month. One portrait PNG, 1024x1280 (Telegram keeps it
sharp), dark background that reads well in both Telegram themes. No red anywhere: the market is not the
owner's merit or fault, a weak day is just a lighter square. The parts (sheet, tiles, panel, palette by role,
Inter font) live in planner/services/charts.py; this module only lays the month out.
"""

from __future__ import annotations

import calendar
import math
from dataclasses import dataclass, field

from matplotlib.patches import FancyBboxPatch

from planner.services.charts import (
    BENCH, BG, BODY, GRID, HEAT, INK, MINE, MOOD, MUTED, num, panel, signed, sheet, tiles, title, to_png,
)
from planner.text.dates import WEEKDAY_SHORT

WEEKDAYS = [d.capitalize() for d in WEEKDAY_SHORT]


@dataclass
class ChartData:
    year: int
    month: int
    title: str  # «Октябрь 2026»
    tiles: list[tuple[str, str]]  # up to three (big number, caption)
    done: list[int]  # per day of the month
    total: list[int]
    best_day: int | None
    trainings: list[int]  # per calendar week touching the month
    training_target: int | None = None
    mood: list[int | None] = field(default_factory=list)  # per day, None = not answered
    portfolio: list[tuple[int, float]] = field(default_factory=list)  # (day of month, % to the first day)
    imoex: list[tuple[int, float]] = field(default_factory=list)
    week_labels: list[str] = field(default_factory=list)  # «05.10» per bar


def render(d: ChartData, dpi: int = 100) -> bytes:
    fig = sheet(1024, 1280, dpi)
    title(fig, d.title)
    tiles(fig, d.tiles[:4])

    show_mood = sum(1 for m in d.mood if m) >= 5
    lines = [(n, pts, c) for n, pts, c in (("портфель", d.portfolio, MINE), ("IMOEX", d.imoex, BENCH)) if len(pts) >= 5]
    show_series = bool(lines)
    # A person with no gym days and no training in the month (a guest) gets no empty trainings panel
    show_trainings = bool(d.training_target or sum(d.trainings))
    middle = show_trainings or show_mood
    rows = [.55, 1.6] + ([1] if middle else []) + ([.75] if show_series else [])
    gs = fig.add_gridspec(len(rows), 2, height_ratios=rows, hspace=.5, wspace=.25,
                          left=.06, right=.96, top=.95, bottom=.05)

    ax = fig.add_subplot(gs[1, :])
    ax.axis("off")
    weeks = calendar.Calendar().monthdayscalendar(d.year, d.month)
    for r, week in enumerate(weeks):
        for c, day in enumerate(week):
            if not day:
                continue
            total, done = d.total[day - 1], d.done[day - 1]
            level = None if total == 0 else math.ceil(4 * done / total)
            edge = INK if day == d.best_day else (GRID if level is None else "none")
            ax.add_patch(FancyBboxPatch((c + .06, -r - .94), .88, .88, boxstyle="round,pad=0,rounding_size=.12",
                                        fc=BG if level is None else HEAT[level], ec=edge, lw=3))
            ax.text(c + .14, -r - .2, str(day), fontsize=14, va="top", color=INK if (level or 0) >= 2 else MUTED)
    ax.set_xlim(0, 7)
    ax.set_ylim(-len(weeks), .45)
    for c, name in enumerate(WEEKDAYS):
        ax.text(c + .5, .12, name, ha="center", color=MUTED, fontsize=14)

    if show_trainings:
        a = panel(fig, gs[2, 0] if show_mood else gs[2, :], "Тренировки по неделям")
        xs = list(range(len(d.trainings)))
        a.bar(xs, d.trainings, width=.6, color=BODY)
        if d.training_target:
            a.axhline(d.training_target, color=MUTED, ls=(0, (4, 4)), lw=2)
        a.set_xticks(xs, d.week_labels if len(d.week_labels) == len(xs) else [f"{i + 1} нед" for i in xs])
        a.set_ylim(0, max([*d.trainings, d.training_target or 0, 1]) + .8)
        a.set_xlim(-.6, max(len(xs), 5) - .4)  # a short month (or the bot's first week) keeps narrow bars
        for x, v in zip(xs, d.trainings, strict=False):
            a.text(x, v + .1, str(v), ha="center", color=INK, fontsize=14)

    if show_mood:
        known = [m for m in d.mood if m]
        m = panel(fig, gs[2, 1] if show_trainings else gs[2, :],
                  f"Настроение · в среднем {num(round(sum(known) / len(known), 1))}")
        m.plot(range(1, len(d.mood) + 1), [v or float("nan") for v in d.mood], color=MOOD, lw=3, marker="o", ms=6)
        m.set_ylim(.5, 5.5)
        m.set_yticks([1, 3, 5])
        m.set_xticks(sorted({1, 10, 20, len(d.mood)}))

    if show_series:
        shown = [(n.capitalize() if n == "портфель" else n, signed(pts[-1][1])) for n, pts, _ in lines]
        p = panel(fig, gs[len(rows) - 1, :], " · ".join(f"{n} {v}%" for n, v in shown) if len(shown) > 1
                  else f"{shown[0][0]}: {shown[0][1]}% за месяц")
        span = max(abs(v) for _, pts, _ in lines for _, v in pts) or 1
        last_day = max(pts[-1][0] for _, pts, _ in lines)
        ends = sorted((pts[-1][1], n) for n, pts, _ in lines)
        nudge = {n: 0.0 for _, n in ends}
        if len(ends) == 2 and ends[1][0] - ends[0][0] < span * .16:  # close ends: push the names apart
            nudge[ends[0][1]], nudge[ends[1][1]] = -span * .08, span * .08
        for n, pts, color in lines:
            xs, ys = [x for x, _ in pts], [y for _, y in pts]
            p.plot(xs, ys, color=color, lw=3)
            p.plot(xs[-1], ys[-1], "o", color=color, ms=9)
            p.text(xs[-1] + .6, ys[-1] + nudge[n], n, color=INK, fontsize=14, va="center")
        p.axhline(0, color=MUTED, lw=1.2)
        p.set_xlim(1, last_day + 5)
        p.set_xticks(sorted({t for t in (1, 10, 20) if t < last_day} | {last_day}))

    return to_png(fig)
