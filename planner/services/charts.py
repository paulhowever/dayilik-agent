"""Drawing kit for the bot's pictures: one dark sheet, one font, one palette by role.

Every picture (the month, later the portfolio card) is built from the same parts so the eye learns where things
are: a sheet, a title, a row of number tiles, panels with the title on the left, numbers through fmt_decimal.
Colour means a ROLE, not a series: blue is mine (plan, portfolio), orange is the yardstick (IMOEX), green is the
body (trainings), violet is mood. There is no red: the market is neither the owner's merit nor his fault, a weak day
is a lighter square. Inter (OFL, planner/services/fonts) with DejaVu Sans as the fallback; emoji never go into a
picture (they render as boxes), only into captions. Drawing is code only: the model sees no data here and writes no
caption. Pure drawing, no feature imports (tests/test_layers.py).
"""

from __future__ import annotations

import io
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
from matplotlib import font_manager  # after choosing the backend
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter

from planner.text.ru import fmt_decimal

BG, INK, MUTED, GRID = "#16181d", "#eceae4", "#9a988f", "#2a2d34"
MINE, BENCH, BODY, MOOD = "#3987e5", "#d95926", "#199e70", "#9085e9"
HEAT = ["#262a33", "#0e4429", "#006d32", "#26a641", "#39d353"]  # 0 = nothing closed that day

FONT = "Inter"
FONT_BOLD = FONT  # the weight is picked by `weight="bold"`, the file by the font manager
FONT_FAMILY = [FONT, "DejaVu Sans"]


def _register_fonts() -> None:
    folder = Path(__file__).parent / "fonts"
    for ttf in sorted(folder.glob("*.ttf")):
        try:
            font_manager.fontManager.addfont(str(ttf))
        except OSError:  # a missing or damaged file: DejaVu (shipped with matplotlib) draws instead
            pass
    matplotlib.rcParams["font.family"] = FONT_FAMILY


_register_fonts()


def num(v: float) -> str:
    return fmt_decimal(f"{v:g}").replace("-", "−")


def signed(v: float, digits: int = 1) -> str:
    return fmt_decimal(f"{v:+.{digits}f}").replace("-", "−")


def sheet(width: int, height: int, dpi: int = 100) -> Figure:
    return Figure(figsize=(width / dpi, height / dpi), dpi=dpi, facecolor=BG)


def title(fig: Figure, text: str, sub: str = "") -> None:
    fig.text(.06, .965, text, fontsize=34, weight="bold", va="top", color=INK)
    if sub:
        fig.text(.06, .925, sub, fontsize=14, va="top", color=MUTED)


def tiles(fig: Figure, items: list[tuple[str, str]], y: float = .885) -> None:
    """Up to four «big number, small caption» pairs in a row."""
    step = .235 if len(items) > 3 else .31
    for i, (big, small) in enumerate(items[:4]):
        fig.text(.06 + i * step, y, big, fontsize=40, weight="bold", va="top", color=INK)
        fig.text(.06 + i * step, y - .053, small, fontsize=15, color=MUTED, va="top")


def panel(fig: Figure, spec, name: str, *, formatter=num):  # matplotlib types
    a = fig.add_subplot(spec, facecolor=BG)
    a.set_title(name, loc="left", fontsize=17, pad=10, color=INK)
    a.spines[:].set_visible(False)
    a.grid(axis="y", color=GRID, lw=1.2)
    a.set_axisbelow(True)
    a.tick_params(length=0, colors=MUTED, labelsize=13)
    a.yaxis.set_major_formatter(FuncFormatter(lambda v, _: formatter(v)))
    return a


def to_png(fig: Figure) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG)
    return buf.getvalue()
