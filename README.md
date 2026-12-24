# dayilik

[![CI](https://github.com/paulhowever/dayilik-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/paulhowever/dayilik-agent/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776ab)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f)](LICENSE)
&nbsp; [Русская версия](README.ru.md)

**A planner bot for Telegram that keeps a person's plan from plain messages. The model proposes; the code decides.**

A language model reads a message and answers in JSON: what to record, or which action on which item. It cannot write
to the plan. Code checks the answer with 21 guards, asks «Да» (yes) before any change the model proposes to an item
already in the plan, and writes the receipt from what was really recorded, not from the model's words. The failure it
is built against: the model says «done» and nothing was done.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/chat-dark.svg">
  <img src="docs/img/chat-light.svg" width="430" alt="A talk with the bot in a terminal: an item is added, moved after a question, and the move is undone">
</picture>

```bash
git clone https://github.com/paulhowever/dayilik-agent && cd dayilik-agent
uv run dayilik chat                           # talk to the bot in a terminal
uv run dayilik trace --case move-1 says_done  # a wrong model answer on its way through the guards
uv run dayilik eval                           # the evaluation, in about a minute
```

No key, no network, no Telegram; only [uv](https://docs.astral.sh/uv/). The picture is the output of the first command.

<!-- evals: headline -->
| silent mistakes in 1282 test runs | share, 95% interval |
|---|---|
| without the guards | 32% [29, 34] |
| with the guards | 18% [16, 20] |

Each run gives the bot a model answer broken on purpose in one of 51 known ways; a mistake is *silent* when the person
is not shown it. So this measures the code around a model, not how often a model errs. The tasks, the rest of the
numbers and the limits are in [the evaluation](#the-evaluation).

In daily use by its author, a student at ITMO University, since October 2026. The bot speaks Russian.

## How one message travels

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/flow-dark.svg">
  <img src="docs/img/flow-light.svg" width="440" alt="The way of a message: the model proposes, the guards check, the code decides and records, the receipt comes from the journal">
</picture>

`dayilik trace` prints this path for one message. Here the model answers «Перенёс» (moved) and proposes no action:

```text
message    перенеси лабу по акустике на пятницу
proposal   text = Перенёс: лаба по акустике, на пятницу.
guards     claims_deed: «Перенёс: лаба по акустике, на пятницу.» → removed
journal    no rows: the plan is as it was
reply      Не записал: напиши дело одной строкой, пришлю квитанцию. Снять дату —
           ответь на квитанцию «без даты», убрать записанное — «Не то» под ней.
```

Without the guard the person would read «Перенёс» and find the lab on its old day a week later. With it the false claim
is gone, though the reply in its place does not say that the lab was not moved. The prompt already forbids such claims;
the guards are for the answer that makes one anyway. More in [docs/architecture.md](docs/architecture.md).

## The guards

A guard is a plain function in [planner/guards](planner/guards) that overrules one kind of well-formed and wrong answer:
it corrects a value, refuses the answer or, where it only suspects, adds a line under it. Seven of the 21:

| guard | what it stops |
|---|---|
| `claims_deed` | «Готово, перенёс» (done, moved) with nothing changed and nothing proposed |
| `unlike_the_plan` | «Лаба стоит на пятницу» (the lab is on Friday) after a request to move it, with nothing moved: the reply stays, and a line under it says that the plan was not changed |
| `last_year` | «кр 5 янв» (a test on 5 Jan) written in October and put on last January |
| `sending_time` | «завтра купить хлеб» (buy bread tomorrow), sent at 11:00, put on tomorrow 11:00 |
| `title_in_his_words` | «отчёт сдать» (hand in the report) turned into «защита отчёта» (the report's defence), a title the person never wrote |
| `lost_line` | the third deed of a list, gone without a word |
| `second_request` | «перенеси … и купить хлеб» (move … and buy bread): a move and a new item at once, of which only the move had its «Да» |

They are rules over Russian text and over the values of the answer, not a second model. They cost no calls and are
always on in the bot. Some are one line, and behind `unlike_the_plan` is a file of rules.

## The evaluation

**The question:** when the model's answer is wrong in a known way, does the wrong thing reach the plan or the reply, and
how much of that do the guards stop?

A **task** is a message, the plan before it and the right model answer. A **fault** is one named change of that answer:
a claim with no action, a date of last year, a request dropped. There are 51. A **run** sends the message through the
production dispatcher with the faulty answer in place of the model, with the guards and with all of them off.

<!-- evals: totals -->
| | first set, 1248 runs | second set, 1282 runs |
|---|---|---|
| silent, without the guards | 33% [30, 35] | 32% [29, 34] |
| silent, with the guards | 17% [15, 20] | 18% [16, 20] |
| something wrong in the plan, without | 51% [47, 55] | 52% [48, 55] |
| something wrong in the plan, with | 38% [34, 43] | 41% [37, 45] |
| right answers made worse by the guards | 3 of 77 | 4 of 81 |

Shares with 95% intervals. In 11 of the runs of the second set the person still reads the false sentence, with the bot's
line under it that nothing was changed; counted as silent they make the share 19%, not 18%. The guards were fixed while
looking at the first set; the second was frozen by its hash before any fix. The picture is the second set, fault by
fault:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/evals-dark.svg">
  <img src="docs/img/evals-light.svg" width="440" alt="The second task set: the silent share of each fault with the guards and without, with 95% intervals">
</picture>

What it found:

- **A claim with nothing behind it is mostly caught.** «Перенёс» with no action ends silent in 67 of 67 runs without the
  guards and in 14 of 67 with them. This is most of the result: four faults of this kind make 130 of the 178 runs of
  difference, and for 42 of the 51 faults the silent count is the same either way.
- **A mistake is made visible more often than kept out.** A wrong plan is hardly rarer: 52% of the runs without the
  guards, 41% with them.
- **True replies are spoiled too.** Of 150 true replies in ordinary talk, a joke or an answer to thanks, the guards
  replace 9, 6% [3, 11]. An earlier version of them replaced 18.
- **Gaps stay open.** In reply to a request, small talk passes in four runs of five, and so does «the lab is on Friday»
  said of a lab that is not. «Такого в плане нет» (no such thing in the plan) of an item that is there always passes. A
  stricter check stopped more of them and contradicted true replies; it was taken out.

What it does not show:

- **Not an error rate.** The faults are synthetic. No hosted model has been run through the tasks, and there are no
  numbers from daily use.
- **Not a blind test.** Both task sets have one author, who knew the gaps of the first when making the second. The
  second set was frozen before the fixes, but the fixes were written against the list of faults both sets share, and
  they make a third of the result: the guards lowered its silent share by 9 points before the fixes and by 14 after. Its
  rows were also read before the last change of the guards and of the scoring.
- **Thin evidence per row.** The tasks come from templates and a language model, unchecked by a person, and the runs of
  one fault share a few wordings.

Every row, the numbers before the fixes and the other limits are in [evals/README.md](evals/README.md).

**The same question about other agents.** [FalseDone](https://github.com/paulhowever/falsedone), a separate study,
asks it of 8,450 published runs of τ²-bench, a public benchmark of tool-using agents, with 17 code checks. Looking for
the claimed change in the tool log of the run, the nearest thing there to `claims_deed`, caught 3.9% of the false
«done»: in 98% of them something was changed, only not the right thing. A check of this kind is narrow, there as here.

## What the bot does

- **Records** tasks, events, deadlines and notes from free words, with a receipt and «Не то» (not that) under it.
- **Changes** on request, each after «Да»: done, move, drop, rename, skip one occurrence.
- **Answers** questions about the plan; the lines of the answer are drawn by code.
- **Reminds** when asked, and sends a morning plan and an evening review inside quiet hours and a daily limit.
- **Reads** voice with a local Whisper model, photos and PDF files with the chat model.
- **Syncs** dated items to an iCloud calendar, hosts several people with a database file each, has a Mini App.

## Run it

```bash
cp .env.example .env    # BOT_TOKEN from @BotFather, then the key of one model
uv run python -m planner
```

Send `/whoami` to the bot, put the id into `OWNER_ID` and start it again. `LLM_ORDER` names the providers: `anthropic`
(Claude Haiku 5.5 by default), `gigachat`, or `openai` for any server with OpenAI's chat completions, a local one
included. **A 3B model connects and cannot plan:** in the one kept run of `qwen2.5:3b`, 18 of 77 tasks right with the
guards and 30 silent. Docker, a local model, backups and the limits are in [docs/self-hosting.md](docs/self-hosting.md).

To work on the code:

```bash
uv run pytest -q                    # more than 5,500 tests, offline, in a random order
uv run ruff check . && uv run python -m scripts.typecheck
uv run python -m scripts.pictures   # redraw the pictures of this page from the real output
```

The numbers, the tables, the trace and the pictures of this page are checked against their sources by a test.

## Limitations

- **Russian only**, and one time zone: `Europe/Moscow` is written into the prompts and the texts.
- **The guards are rules, not understanding.** A wording they do not know passes, as «не вижу» shows.
- **A forwarded message is not marked as someone else's text.** The defence is the «Да» gate and a closed list of
  actions; a forward can still add an item ([docs/threat-model.md](docs/threat-model.md)).
- **With a hosted model, the message and two weeks of the plan leave the server** on every call. Card numbers and
  codes are masked; names and addresses are not.
- **Built around one person's use:** some settings name integrations with the author's own accounts, which are not
  in this repository.

## Where the history comes from

This repository is a cleaned export of a private one, where the bot has been developed since 25 October 2026. The
commits keep their dates and their order. A message is cut to its subject line, and some subjects were reworded. The
integrations with the author's own accounts, the design notes and the plans are left out. The tests and the deploy
scripts appear only in their final version, an old version of a file keeps only the comments and Russian strings the
final code still has, and some example words differ from the private ones on purpose. So an old commit may not run as it
did.

**Documents:** [architecture](docs/architecture.md) · [design decisions](docs/decisions.md) ·
[threat model](docs/threat-model.md) · [self-hosting](docs/self-hosting.md) · [the evaluation](evals/README.md) ·
[MIT](LICENSE)
