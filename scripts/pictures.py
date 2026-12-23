"""The pictures of the README, drawn from what the code prints and holds, in a light and a dark version.

    uv run python -m scripts.pictures

`chat` is the transcript of `dayilik chat` without a model, `evals` the silent share of evals/results.json with its
intervals, `flow` the way of a message with the guards counted from their registry. Nothing is typed in by hand but the
lines said to the bot and the labels of the diagram, so a picture changes when the code does; tests/test_readme.py
fails when a file differs from a fresh drawing.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import textwrap
from collections.abc import Sequence
from html import escape
from pathlib import Path
from typing import Any

from planner import cli, guards

ROOT = Path(__file__).resolve().parent.parent
_APART = ROOT / "tools" / "export_public" / "public"  # a checkout that keeps this README apart from its own
HOME = _APART if _APART.is_dir() else ROOT  # the folder of README.md
PICTURES = HOME / "docs" / "img"
RESULTS = ROOT / "evals" / "results.json"
SHOWN = "second"  # the task set of the chart: the one the guards were not fixed against
SAID = ("сдать отчёт по практике до пятницы", "отчёт перенесли на понедельник", "1", "/undo")
MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace"
SANS = "system-ui,-apple-system,'Segoe UI',Helvetica,Arial,sans-serif"
# surface, text, secondary text, axis, grid, border, the two series (with the guards, without), a box of plain code
THEMES = {
    "light": {"surface": "#ffffff", "ink": "#191919", "dim": "#666666", "axis": "#c2c2c2", "grid": "#e7e7e7",
              "border": "#e7e7e7", "with": "#257de0", "without": "#f47230", "fill": "#f4f8fe"},
    "dark": {"surface": "#191919", "ink": "#efefef", "dim": "#9c9c9c", "axis": "#474747", "grid": "#303030",
             "border": "#303030", "with": "#338ced", "without": "#e76624", "fill": "#1d2632"},
}
Theme = dict[str, str]


def _svg(width: int, height: int, label: str, body: Sequence[str], t: Theme) -> str:
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'role="img" aria-label="{escape(label)}">',
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" fill="{t["surface"]}" '
        f'stroke="{t["border"]}"/>', *body, "</svg>", ""])


def _text(x: float, y: float, said: str, fill: str, *, size: int = 13, font: str = SANS, anchor: str = "start",
          weight: str = "400") -> str:
    return (f'<text x="{x:g}" y="{y:g}" font-family="{font}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}" xml:space="preserve">{escape(said)}</text>')


# --- the terminal ---------------------------------------------------------------------------------------------------

def transcript(said: Sequence[str] = SAID) -> list[str]:
    """What `dayilik chat` prints for these lines, without the greeting: the recorded answers and a stopped clock."""
    lines: list[str] = []
    left = list(said)

    async def read() -> str | None:
        if not left:
            return None
        lines.append(f"\n> {left[0]}")
        return left.pop(0)

    with tempfile.TemporaryDirectory(prefix="dayilik-") as folder:
        asyncio.run(cli.chat(cli.demo_settings(folder), read, lines.append, recorded=True))
    return "\n".join(lines[1:]).strip("\n").splitlines()


def chat(t: Theme, columns: int = 50) -> str:
    size, step, pad = 13, 20, 20
    rows: list[tuple[str, str, str]] = [("$ uv run dayilik chat", t["dim"], "400")]
    for line in ["", *transcript()]:
        typed, buttons = line.startswith("> "), line.startswith("[1]")
        for part in textwrap.wrap(line, columns, subsequent_indent="  ") or [""]:
            rows.append((part, t["dim"] if buttons else t["ink"], "600" if typed else "400"))
    width, height = round(columns * size * 0.6) + 2 * pad, len(rows) * step + 2 * pad - 6
    body = [_text(pad, pad + 10 + n * step, row, fill, size=size, font=MONO, weight=weight)
            for n, (row, fill, weight) in enumerate(rows) if row]
    return _svg(width, height, "A talk with the bot in a terminal: an item added, moved after a question, and undone",
                body, t)


# --- the evaluation -------------------------------------------------------------------------------------------------

def sets() -> dict[str, dict[str, Any]]:
    """The task sets of evals/results.json, by name."""
    return {name: made for name, made in json.loads(RESULTS.read_text(encoding="utf-8")).items() if name != "about"}


def rows_of(made: dict[str, Any]) -> list[tuple[str, list[float], list[float]]]:
    """(fault, silent with the guards, silent without) of the faults where the guards change the silent share or leave
    half of it; then the total. Shares with their 95% intervals, as the table prints them."""
    def both(s: dict[str, Any]) -> tuple[list[float], list[float]]:
        return s["with"]["share"]["silent"], s["without"]["share"]["silent"]
    rows = [(name, *both(s)) for name, s in made["faults"].items()
            if s["with"]["silent"] != s["without"]["silent"] or s["with"]["share"]["silent"][0] >= 0.5]
    rows.sort(key=lambda row: (row[1][0] - row[2][0], row[1][0], row[0]))
    return [*rows, ("all the faults", *both(made["total"]))]


def evals(t: Theme, made: dict[str, Any], title: str) -> str:
    rows = rows_of(made)
    width, left, right, top, step = 440, 164, 20, 78, 24
    scale = (width - left - right) / 100
    bottom = top + len(rows) * step
    height = bottom + 52

    def x(share: float) -> float:
        return round(left + 100 * share * scale, 1)
    body = [_text(20, 28, title, t["ink"], size=14, weight="600"),
            f'<circle cx="26" cy="48" r="5" fill="{t["with"]}"/>', _text(38, 52, "with the guards", t["dim"], size=12),
            f'<circle cx="160" cy="48" r="5" fill="{t["without"]}"/>', _text(172, 52, "without", t["dim"], size=12),
            _text(238, 52, "line: 95% interval", t["dim"], size=12)]
    for tick in (0, 25, 50, 75, 100):
        body += [f'<line x1="{x(tick / 100)}" y1="{top - 8}" x2="{x(tick / 100)}" y2="{bottom}" stroke="{t["grid"]}"/>',
                 _text(x(tick / 100), bottom + 18, f"{tick}%", t["dim"], size=11, anchor="middle")]
    for n, (name, on, off) in enumerate(rows):
        y, last = top + n * step + step / 2, n == len(rows) - 1
        if last:
            body.append(f'<line x1="20" y1="{y - step / 2}" x2="{width - right}" y2="{y - step / 2}" '
                        f'stroke="{t["axis"]}"/>')
        body.append(_text(left - 12, y + 4, name, t["ink"], size=12, font=SANS if last else MONO, anchor="end",
                          weight="600" if last else "400"))
        for (p, low, high), dy, colour in ((on, -4.5, t["with"]), (off, 4.5, t["without"])):
            body += [f'<line x1="{x(low)}" y1="{y + dy}" x2="{x(high)}" y2="{y + dy}" stroke="{colour}" '
                     f'stroke-width="2" stroke-linecap="round" opacity="0.45"/>',
                     f'<circle cx="{x(p)}" cy="{y + dy}" r="4" fill="{colour}" stroke="{t["surface"]}" '
                     f'stroke-width="1.5"/>']
    body.append(_text(20, height - 14, "Share of the runs that end silent, by the kind of fault.", t["dim"], size=12))
    return _svg(width, height, f"{title}: the silent share of each fault with the guards and without", body, t)


# --- the way of a message -------------------------------------------------------------------------------------------

def flow(t: Theme) -> str:
    steps = [
        ("A message", "from Telegram, or typed in a terminal", False),
        ("The model proposes", "JSON under a schema: what to record, or which action", False),
        (f"{len(guards.REGISTRY)} guards", "code corrects a value or refuses the answer", True),
        ("The code decides", "a new item is recorded; a change waits for «Да»", True),
        ("The plan and the journal", "SQLite: each change is a row that /undo takes back", True),
        ("The receipt", "built from what was written, not from the model", True),
    ]
    width, pad, box, gap = 440, 20, 58, 22
    height = 2 * pad + len(steps) * box + (len(steps) - 1) * gap + 26
    body = [f'<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{t["dim"]}"/></marker></defs>']
    for n, (name, what, ours) in enumerate(steps):
        y = pad + n * (box + gap)
        body += [f'<rect x="{pad}" y="{y}" width="{width - 2 * pad}" height="{box}" rx="8" '
                 f'fill="{t["fill"] if ours else t["surface"]}" stroke="{t["with"] if ours else t["axis"]}" '
                 f'stroke-width="{1.5 if ours else 1}"/>',
                 _text(pad + 16, y + 24, name, t["ink"], size=15, weight="600"),
                 _text(pad + 16, y + 44, what, t["dim"], size=13)]
        if n:
            body.append(f'<line x1="{width / 2:g}" y1="{y - gap + 2}" x2="{width / 2:g}" y2="{y - 3}" '
                        f'stroke="{t["dim"]}" stroke-width="1.5" marker-end="url(#a)"/>')
    body.append(_text(pad, height - 14, "Blue outline: plain code, no model.", t["dim"], size=12))
    return _svg(width, height, "The way of a message: the model proposes, guards check, the code decides and records, "
                               "the receipt comes from the journal", body, t)


def build() -> dict[str, str]:
    """File name -> its text."""
    out: dict[str, str] = {}
    for mode, t in THEMES.items():
        out[f"chat-{mode}.svg"] = chat(t)
        out[f"flow-{mode}.svg"] = flow(t)
        out[f"evals-{mode}.svg"] = evals(t, sets()[SHOWN], f"The {SHOWN} task set")
    return out


def main(argv: list[str]) -> None:
    folder = Path(argv[0]) if argv else PICTURES
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in build().items():
        (folder / name).write_text(text, encoding="utf-8")
        print(folder / name)


if __name__ == "__main__":
    main(sys.argv[1:])
