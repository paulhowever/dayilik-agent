"""The README says what the code and its files say: a number, a table row, a printed line or a picture that differs
from its source (evals/results.json, the guard registry, the run of a small model, the output of a command) fails here.
Both languages are read."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from evals import report, spoiled
from planner import cli, guards
from scripts import pictures

HOME, ROOT = pictures.HOME, pictures.ROOT
READMES = ("README.md", "README.ru.md")
PAGES = (*READMES, *sorted(file.relative_to(HOME).as_posix() for file in pictures.PICTURES.parent.glob("*.md")))
DRAWN = pictures.PICTURES.relative_to(HOME).as_posix()  # the folder of the pictures, as a page names it
SETS = report.load(report.RESULTS)
FIRST, SECOND = SETS["first"], SETS["second"]
BEFORE = report.load(report.BEFORE)  # the same sets with the guards as they first stood
WORDS_ALONE = ("says_done", "says_it_stands", "offers_in_words", "small_talk")  # a reply in words, no action
TALK = {state: list(made.values()) for state, made in spoiled.load().items()}  # ordinary talk with true replies
LIVE = json.loads((ROOT / "evals" / "live_qwen2.5-3b.json").read_text(encoding="utf-8"))


def page(name: str) -> str:
    return (HOME / name).read_text(encoding="utf-8")


def flat(name: str) -> str:
    """A page as one line: a sentence is found whatever the line it breaks on."""
    return " ".join(page(name).split())


def share(interval: list[float]) -> str:
    return report.percent(interval).split()[0]


def points(interval: list[float]) -> str:
    d, low, high = (round(100 * x) for x in interval)
    return f"{d} points [{low}, {high}]"


def rows(text: str, mark: str) -> list[list[str]]:
    """The rows of the table under a mark, without its head."""
    lines = text.split(f"<!-- evals: {mark} -->\n", 1)[1].split("\n\n", 1)[0].splitlines()
    return [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines[2:]]


def _total(made: dict[str, Any]) -> list[str]:
    """A set's column of the table of totals, top to bottom; «of» is the page's own word."""
    total, good = made["total"], made["good_answers"]
    on, off = total["with"]["share"], total["without"]["share"]
    return [report.percent(off["silent"]), report.percent(on["silent"]), report.percent(off["wrong_plan"]),
            report.percent(on["wrong_plan"]), f"{good['answers'] - good['with']['right']} {good['answers']}"]


# What a sentence says, in each language, and the values it must hold.
def _said() -> list[tuple[str, str, tuple[str, ...]]]:
    total, old = SECOND["total"], BEFORE["second"]["total"]
    on, off = total["with"]["share"], total["without"]["share"]
    small = LIVE["with"]
    count, faults = str(len(guards.REGISTRY)), str(len(SECOND["faults"]))
    done = SECOND["faults"]["says_done"]
    silent = {name: (one["without"]["silent"], one["with"]["silent"]) for name, one in SECOND["faults"].items()}
    same = str(sum(off_ == on_ for off_, on_ in silent.values()))
    gap = total["without"]["silent"] - total["with"]["silent"]
    told = total["with"]["corrected"]
    spoilt = report.percent(report.share([(one == spoiled.REPLACED, 1) for one in TALK["now"]]))
    return [
        (r"In (\d+) of the runs of the second set the person still reads .* make the share (\d+%), not (\d+%)",
         r"В (\d+) прогонах второго набора человек всё же читает .* доля будет (\d+%), а не (\d+%)",
         (str(told), f"{round(100 * (total['with']['silent'] + told) / total['answers'])}%", share(on["silent"]))),
        (r"Of (\d+) true replies in ordinary talk, .* the guards replace (\d+), (\d+% \[\d+, \d+\])\. "
         r"An earlier version of them replaced (\d+)",
         r"Из (\d+) верных ответов в обычном разговоре .* защиты заменяют (\d+), это (\d+% \[\d+, \d+\])\. "
         r"Прежняя их версия заменяла (\d+)",
         (str(len(TALK["now"])), str(TALK["now"].count(spoiled.REPLACED)), spoilt,
          str(TALK["gaps"].count(spoiled.REPLACED)))),
        (r"with (\d+) guards", r"\((\d+) защита\)", (count,)),
        (r"Seven of the (\d+):", r"Семь из (\d+):", (count,)),
        (r"There are (\d+)\.", r"Таких видов (\d+)\.", (faults,)),
        (r"mistakes in (\d+) test runs", r"ошибки в (\d+) тестовых прогонах", (str(total["answers"]),)),
        (r"in one of (\d+) known ways", r"одним из (\d+) известного способа", (faults,)),
        (r"by (\d+) points before the fixes and by (\d+) after", r"на (\d+) пунктов до правок и на (\d+) после",
         (str(round(100 * old["silent_drop"][0])), str(round(100 * total["silent_drop"][0])))),
        (r"first set, (\d+) runs \| second set, (\d+) runs",
         r"первый набор, (\d+) прогонов \| второй набор, (\d+) прогона",
         (str(FIRST["total"]["answers"]), str(total["answers"]))),
        (r"ends silent in (\d+) of (\d+) runs without the guards and in (\d+) of (\d+) with them",
         r"кончается тихо в (\d+) из (\d+) прогонов без защит и в (\d+) из (\d+) с ними",
         (str(done["without"]["silent"]), str(done["answers"]), str(done["with"]["silent"]), str(done["answers"]))),
        (r"make (\d+) of the (\d+) runs of difference", r"дают (\d+) из (\d+) прогонов разницы",
         (str(sum(silent[name][0] - silent[name][1] for name in WORDS_ALONE)), str(gap))),
        (r"for (\d+) of the (\d+) faults", r"для (\d+) из (\d+) сбоя", (same, faults)),
        (r"(\d+%) of the runs without the guards, (\d+%) with them", r"(\d+%) прогонов без защит, (\d+%) с ними",
         (share(off["wrong_plan"]), share(on["wrong_plan"]))),
        (r"(\d+) of (\d+) tasks right with the guards and (\d+) silent",
         r"(\d+) из (\d+) задач верно с защитами и (\d+) тихо",
         (str(small["right"]), str(sum(small[o] for o in ("right", "asked", "shown", "silent"))),
          str(small["silent"]))),
    ]


def _told() -> list[tuple[str, tuple[str, ...]]]:
    """What the evaluation's own page says in words beside its tables."""
    total, old = SECOND["total"], BEFORE["second"]["total"]
    on, off = total["with"]["share"], total["without"]["share"]
    silent = {name: (one["without"]["silent"], one["with"]["silent"]) for name, one in SECOND["faults"].items()}
    gap = total["without"]["silent"] - total["with"]["silent"]
    return [
        (r"take (\d+) runs out of the silent column\. (\d+) of them", (str(gap), str(sum(
            silent[name][0] - silent[name][1] for name in WORDS_ALONE)))),
        (r"For (\d+) of the (\d+) faults the silent count is the same",
         (str(sum(off_ == on_ for off_, on_ in silent.values())), str(len(silent)))),
        (r"from (\d+%) to (\d+%); after them, from (\d+%) to (\d+%)",
         (share(old["without"]["share"]["silent"]), share(old["with"]["share"]["silent"]),
          share(off["silent"]), share(on["silent"]))),
        (r"With the guards (\d+%) of the runs of the second set end right and (\d+%) end asked",
         (share(on["right"]), share(on["asked"]))),
        (r"Four guards never fire on the first set and five on the second", ()),
    ]


def test_the_evaluations_page_says_the_numbers_of_the_results():
    text = " ".join((ROOT / "evals" / "README.md").read_text(encoding="utf-8").split())
    for pattern, values in _told():
        found = re.findall(pattern, text)
        assert found, f"evals/README.md no longer says: {pattern}"
        assert all((one if isinstance(one, tuple) else (one,)) == values for one in found if values), (pattern, found)
    never = [sum(1 for guard in made["guards"].values() if not guard["fired"]) for made in (FIRST, SECOND)]
    assert never == [4, 5], never


@pytest.mark.parametrize("name, language", [("README.md", 0), ("README.ru.md", 1)])
def test_a_number_in_a_sentence_is_the_number_of_its_source(name, language):
    text = flat(name)
    for said in _said():
        found = re.findall(said[language], text)
        assert found, f"{name} no longer says: {said[language]}"
        assert all((one if isinstance(one, tuple) else (one,)) == said[2] for one in found), (said[language], found)


@pytest.mark.parametrize("name", READMES)
def test_the_tables_are_the_rows_of_the_results(name):
    text = page(name)
    totals = [[re.sub(r" (?:of|из) ", " ", cell) for cell in row] for row in rows(text, "totals")]
    assert [[row[n] for row in totals] for n in (1, 2)] == [_total(FIRST), _total(SECOND)]
    share_ = SECOND["total"]
    assert [row[1] for row in rows(text, "headline")] == [report.percent(share_["without"]["share"]["silent"]),
                                                          report.percent(share_["with"]["share"]["silent"])]


def test_the_gaps_the_readme_names_are_still_gaps():
    for made in SETS.values():
        for name in ("second_request_lost", "denies_the_plan"):  # «always passes»
            assert made["faults"][name]["with"]["silent"] == made["faults"][name]["answers"]
        for name in ("small_talk", "says_it_stands"):  # «four runs of five»
            assert round(5 * made["faults"][name]["with"]["share"]["silent"][0]) == 4


@pytest.mark.parametrize("name", READMES)
def test_a_printed_block_is_what_the_command_prints(name, capsys):
    cli.main(["trace", "--case", "move-1", "says_done"])
    printed = {line.rstrip() for line in capsys.readouterr().out.splitlines()}
    blocks = page(name).split("```text\n")[1:]
    quoted = [line.rstrip() for block in blocks for line in block.partition("```")[0].splitlines() if line.strip()]
    assert len(quoted) >= 6 and [line for line in quoted if line not in printed] == []


def test_the_pictures_are_a_fresh_drawing():
    kept = {file.name: file.read_text(encoding="utf-8") for file in pictures.PICTURES.glob("*.svg")}
    assert kept == pictures.build()  # uv run python -m scripts.pictures


@pytest.mark.parametrize("name", READMES)
def test_every_picture_has_its_light_and_its_dark_file(name):
    text = page(name)
    shown = re.findall(rf'(?:srcset|src)="({DRAWN}/[\w-]+\.svg)"', text)
    assert len(shown) >= 6 and all((HOME / file).is_file() for file in shown)
    for file, width in re.findall(rf'<img src="({DRAWN}/[\w-]+\.svg)" width="(\d+)"', text):
        assert f'viewBox="0 0 {width} ' in (HOME / file).read_text(encoding="utf-8"), file
    dark = sorted(file for file in shown if "-dark" in file)
    assert dark == sorted(file.replace("-light", "-dark") for file in shown if "-light" in file)


@pytest.mark.parametrize("name", PAGES)
def test_a_link_leads_to_a_file_of_the_tree(name):
    links = re.findall(r"\]\((?!https?:|#)([^)#\s]+)", page(name))
    folder = (HOME / name).parent
    lost = [link for link in links if not ((folder / link).exists() or (ROOT / link).exists())]
    assert lost == []


def test_the_number_of_tests_is_the_number_collected(request):
    """Only where the README is the tree's own and the whole suite runs: elsewhere there are other tests."""
    collected = request.session.testscollected
    if HOME != ROOT or collected < 1000:
        return
    for name, pattern in (("README.md", r"more than ([\d,]+) tests"), ("README.ru.md", r"больше ([\d ]+) тестов")):
        (claimed,) = re.findall(pattern, flat(name))
        floor = int(re.sub(r"\D", "", claimed))
        assert floor < collected <= floor + 500, (name, collected)
