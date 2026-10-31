
from __future__ import annotations

import calendar
import io
import math
from dataclasses import dataclass, field

import matplotlib

matplotlib.use("Agg")
from matplotlib.figure import Figure  # after choosing the backend
from matplotlib.patches import FancyBboxPatch
from matplotlib.ticker import FuncFormatter

from planner.text.dates import WEEKDAY_SHORT
from planner.text.ru import fmt_decimal

BG, INK, MUTED, GRID = "#16181d", "#eceae4", "#9a988f", "#2a2d34"
HEAT = ["#262a33", "#0e4429", "#006d32", "#26a641", "#39d353"]  # 0 = nothing closed that day
BAR, MOOD, PF = "#3987e5", "#e0a030", "#9085e9"
WEEKDAYS = [d.capitalize() for d in WEEKDAY_SHORT]
FONT = "DejaVu Sans"


def _num(v: float) -> str:
    return fmt_decimal(f"{v:g}").replace("-", "−")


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
    series_name: str = ""
    series: list[float] = field(default_factory=list)
    week_labels: list[str] = field(default_factory=list)  # «05.10» per bar


def render(d: ChartData, dpi: int = 100) -> bytes:
    fig = Figure(figsize=(10.24, 12.8), dpi=dpi, facecolor=BG)
    fig.text(.06, .965, d.title, fontsize=34, weight="bold", va="top", color=INK, family=FONT)
    for i, (big, small) in enumerate(d.tiles[:3]):
        fig.text(.06 + i * .31, .885, big, fontsize=40, weight="bold", va="top", color=INK, family=FONT)
        fig.text(.06 + i * .31, .832, small, fontsize=15, color=MUTED, va="top", family=FONT)

    show_mood = sum(1 for m in d.mood if m) >= 5
    show_series = len(d.series) >= 5
    rows = [.55, 1.6, 1] + ([.75] if show_series else [])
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
            ax.text(c + .14, -r - .2, str(day), fontsize=14, va="top", family=FONT,
                    color=INK if (level or 0) >= 2 else MUTED)
    ax.set_xlim(0, 7)
    ax.set_ylim(-len(weeks), .45)
    for c, name in enumerate(WEEKDAYS):
        ax.text(c + .5, .12, name, ha="center", color=MUTED, fontsize=14, family=FONT)

    def panel(spec, name: str):  # matplotlib types
        a = fig.add_subplot(spec, facecolor=BG)
        a.set_title(name, loc="left", fontsize=17, pad=10, color=INK, family=FONT)
        a.spines[:].set_visible(False)
        a.grid(axis="y", color=GRID, lw=1.2)
        a.set_axisbelow(True)
        a.tick_params(length=0, colors=MUTED, labelsize=13)
        a.yaxis.set_major_formatter(FuncFormatter(lambda v, _: _num(v)))
        return a

    a = panel(gs[2, 0] if show_mood else gs[2, :], "Тренировки по неделям")
    xs = list(range(len(d.trainings)))
    a.bar(xs, d.trainings, width=.6, color=BAR)
    if d.training_target:
        a.axhline(d.training_target, color=MUTED, ls=(0, (4, 4)), lw=2)
    a.set_xticks(xs, d.week_labels if len(d.week_labels) == len(xs) else [f"{i + 1} нед" for i in xs])
    a.set_ylim(0, max([*d.trainings, d.training_target or 0, 1]) + .8)
    a.set_xlim(-.6, max(len(xs), 5) - .4)  # a short month (or the bot's first week) keeps narrow bars
    for x, v in zip(xs, d.trainings, strict=False):
        a.text(x, v + .1, str(v), ha="center", color=INK, fontsize=14, family=FONT)

    if show_mood:
        known = [m for m in d.mood if m]
        m = panel(gs[2, 1], f"Настроение · в среднем {_num(round(sum(known) / len(known), 1))}")
        m.plot(range(1, len(d.mood) + 1), [v or float("nan") for v in d.mood], color=MOOD, lw=3, marker="o", ms=6)
        m.set_ylim(.5, 5.5)
        m.set_yticks([1, 3, 5])
        m.set_xticks(sorted({1, 10, 20, len(d.mood)}))

    if show_series:
        change = fmt_decimal(f"{d.series[-1]:+.1f}").replace("-", "−")
        p = panel(gs[3, :], f"{d.series_name}: {change}% за месяц")
        days = range(1, len(d.series) + 1)
        p.plot(days, d.series, color=PF, lw=3)
        p.plot(len(d.series), d.series[-1], "o", color=PF, ms=9)
        p.axhline(0, color=MUTED, lw=1.2)
        p.set_xlim(1, len(d.series) + .5)
        p.set_xticks(sorted({t for t in (1, 10, 20) if t < len(d.series)} | {len(d.series)}))

    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG)
    return buf.getvalue()
