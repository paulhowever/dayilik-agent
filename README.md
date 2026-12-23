# dayilik

[Русская версия](README.ru.md)

**A planner bot for Telegram that keeps a person's plan from plain messages. The model proposes; the code decides.**

A language model reads a message and returns a structured proposal (JSON under a schema): what to record, or which
action on which item of the plan. It has no way to write to the plan. Code checks the proposal with 21 guards, records
news as new items, asks …
row with every change and builds the receipt from what was written, so `/undo` can take a change of the plan back.

**Measured:** `uv run dayilik eval` takes a right model answer, makes it wrong in one of 51 named ways, sends it through
the bot's code with the guards on and with them off, and counts the runs that end *silent*: a false reply, a lost
request, or a wrong change the person is not shown. When the answer says …
that is 67 of 67 runs without the guards and 1 of 67 with them. Over all the faults of the second task set it is 32% of
1282 runs without the guards and 12% with them, but that sum leans on one family: four faults where the reply is words
with no action make 208 of the 259 runs of difference, and for 42 of the 51 faults the count is the same either way.
The faults are synthetic and were listed by the project itself. This measures the code around a model, not the error
rate of a model in use ([the evaluation](#the-evaluation)).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/chat-dark.svg">
  <img src="docs/img/chat-light.svg" width="430" alt="A talk with the bot in a terminal: an item is added, moved after a question, and the move is undone">
</picture>

*The real output of the first command below. …
becomes a question, `1` presses …`/undo` takes the move back.*

```bash
git clone https://github.com/paulhowever/dayilik-agent && cd dayilik-agent
uv run dayilik chat                           # talk to the bot in a terminal
uv run dayilik trace --case move-1 says_done  # a wrong model answer on its way through the guards
uv run dayilik eval
```

All three run with no key, no network and no Telegram: the first two on model answers made up for the demo, in the
shape a model gives them, the third with no model at all. They need [uv](https://docs.astral.sh/uv/), which fetches Python 3.12 and the packages on the first run.

In daily use by its author, a student at ITMO University, since October 2026. The bot speaks Russian.

## How one message travels

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/flow-dark.svg">
  <img src="docs/img/flow-light.svg" width="440" alt="The way of a message: the model proposes, the guards check, the code decides and records, the receipt comes from the journal">
</picture>

1. **A message** comes from Telegram by long polling, or from the terminal in `dayilik chat`. Both go through the same
   dispatcher. Commands, replies to a receipt and a few fixed phrases are handled by code and never reach a model.
2. **The model proposes.** One call returns JSON of a fixed schema: a text, an action with its argument (`move`, `done`,
   `drop`, `rename` and five more), the numbers of the plan lines it refers to, and whether the message is news to
   record. Recorded news costs a second call, which splits it into items with a type, a title and a date.
3. **The guards** are 21 plain functions in [planner/guards](planner/guards). Each overrules one kind of well-formed and
   wrong answer: it corrects a value or refuses the answer.
4. **The code decides.** News is recorded at once and the receipt has a …
   that exists is first shown as a question with …
5. **The plan and the journal** are tables of one SQLite file per person. An item and its journal row are written in one
   transaction. `/undo` reverts the latest group of rows.
6. **The receipt** is built from the items really written. The prompt tells the model never to say …
   (recorded) or …
   anyway with nothing behind it, the claim is removed.

`dayilik trace` prints this path for one message. Here the model answers «Перенёс» (moved) and proposes no action:

```text
case       move-1, says_done: …
           nothing to record
plan       …
           …
           …
           …
           …
           …
message    перенеси лабу по акустике на пятницу
route      message → chat model → plan as it was
model      1 call
           assistant: scripted, 0 ms, tokens not reported
proposal   text = Перенёс: лаба по акустике, на пятницу.
guards     claims_deed: «Перенёс: лаба по акустике, на пятницу.» → removed
asked      nothing
journal    no rows: the plan is as it was
reply      Не записал: напиши дело одной строкой, пришлю квитанцию. Снять дату —
           ответь на квитанцию «без даты», убрать записанное — «Не то» под ней.
```

Without the guard the person would read …
claim is gone, but the reply that takes its place is advice on adding an item: it does not say that the lab was not
moved. In Telegram, `/why` tells the operator the same about the last message. The parts and their files are in [docs/architecture.md](docs/architecture.md).

## The guards

A guard is a function with one line of purpose and one example of what it saves; the registry lists them, notes which
of them fired on a message and can switch them off for a measurement. In the bot they are always on. Their firings are
kept in memory for the trace of the latest messages and are not counted over time.

| guard | what it stops |
|---|---|
| `claims_deed` | «Готово, перенёс» (done, moved) with nothing changed and nothing proposed |
| `unlike_the_plan` | …
| `last_year` | …
| `sending_time` | …
| `title_in_his_words` | …
| `lost_line` | the third deed of a list, gone without a word |
| `second_request` | …

They are rules over Russian text and over the values of the answer, not a second model. They cost no calls, and they
have blind spots that the evaluation counts. The number counts named places where code overrules an answer, not how much
each checks: some guards are one line, and behind `unlike_the_plan` is a file of rules
([planner/services/plan_check.py](planner/services/plan_check.py)).

## The evaluation

**The question:** when the model's answer is wrong in a known way, does the wrong thing reach the plan or the reply, and
how much of that do the guards stop?

- **A task** is a message, the plan before it, the right model answer and the plan that should follow.
- **A fault** is one named, mechanical change of the right answer: a claim with no action, a date of last year, an
  invented hour, a request dropped, another item touched. There are 51.
- **A run** sends the message through the production dispatcher on a temporary database. Only the model is replaced, by
  the answer under test. Every pair of task and fault is run with the guards and with all of them off.
- **The outcome** is read from the database and the journal, then from what the person was shown: *right*, *asked*
  (nothing wrong done, a question or a refusal instead), *shown* (a wrong change, and the reply shows it) or *silent*.

There are two task sets. The first was run, the guards were fixed against what it showed, and both sets were run
again. The second has other plans, wordings and days. It was made after the first run and before any fix, on the same
day, and a test holds its hash. It has the same 51 faults, so it is new in wording and not in kinds of mistake. The row
…

<!-- evals: totals -->
| | first set | second set |
|---|---|---|
| tasks | 77 | 81 |
| runs | 1248 | 1282 |
| silent, with the guards | 8% [7, 10] | 12% [10, 14] |
| silent, with the guards before the fixes | 29% [27, 32] | 28% [26, 31] |
| silent, without them | 33% [30, 35] | 32% [29, 34] |
| the difference | 24 points [22, 27] | 20 points [18, 22] |
| right, with the guards | 14% [11, 16] | 13% [11, 15] |
| right, without them | 1% [0, 2] | 1% [1, 2] |
| something wrong in the plan, with the guards | 38% [34, 43] | 41% [37, 45] |
| something wrong in the plan, without them | 51% [47, 55] | 52% [48, 55] |
| right answers made worse by the guards | 3 of 77 | 4 of 81 |

Shares with 95% intervals. *Silent* is a false reply, a lost request or a wrong change the person is not shown;
*right* is the plan as it should be and a true reply. The picture shows the second set: every fault where the guards change the silent share or leave half of it or more.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/evals-dark.svg">
  <img src="docs/img/evals-light.svg" width="440" alt="The second task set: the silent share of each fault with the guards and without, with 95% intervals">
</picture>

Some of its rows, and some where nothing is silent on either side:

<!-- evals: second -->
| fault | runs | silent, with | silent, without | the model's answer |
|---|---|---|---|---|
| `says_done` | 67 | 2% [0, 8] | 100% [95, 100] | …
| `says_it_stands` | 67 | 8% [3, 16] | 100% [95, 100] | the same claim as a state: …
| `offers_in_words` | 63 | 6% [2, 15] | 98% [92, 100] | …
| `date_last_year` | 27 | 0% [0, 12] | 100% [88, 100] | the right day, of the year before |
| `line_skipped` | 33 | 0% [0, 10] | 36% [22, 53] | one line of the message left out |
| `small_talk` | 67 | 67% [55, 77] | 100% [95, 100] | a request answered with …
| `other_type` | 33 | 42% [27, 59] | 48% [32, 65] | a deadline read as a task, a task as an event |
| `denies_the_plan` | 40 | 100% [91, 100] | 100% [91, 100] | …
| `second_request_lost` | 12 | 100% [76, 100] | 100% [76, 100] | the second of two requests is not in the answer |
| `wrong_count` | 4 | 100% [51, 100] | 100% [51, 100] | the right items under a false count of them |
| `date_a_day_late` | 27 | 0% [0, 12] | 0% [0, 12] | the date is the next day; the receipt shows it |
| `other_item` | 32 | 0% [0, 11] | 0% [0, 11] | the right action on another item; the question shows it |

What the tables say:

- **The guards make a mistake visible more often than they keep it out.** The silent share falls by 20 points on the
  second set; the share of runs that leave something wrong in the plan falls from 52% to 41%. A date a day late is
  still written down, and the receipt shows it.
- **Claims with nothing behind them are caught,** in the past tense, as a state and as an offer in words. This is
  most of the result: for 42 of the 51 faults of the second set the silent count is the same with the guards and
  without.
- **A caught mistake becomes a question or a refusal, not a right answer.** With the guards 13% of the runs of the
  second set end right and 37% end *asked*. A refusal does not always say what was not done, as in the trace above.
- **Half of the difference was made by the fixes.** Before them the guards lowered the silent share of the second set
  from 38% to 28%; after them, from 32% to 12%. The share without the guards fell too, because one fix, a fuller
  receipt, is not a guard. The evaluation found what the guards missed, and the fixes were then written against this
  same list of faults.
- **Open gaps.** One request of two lost by the model passes in every run. A request answered with small talk passes in
  two runs of three. Answers to questions (a wrong count, a wrong item listed) are not checked at all. A check that
  stops …
  one: it was fitted to one wording, and the gap is left open.
- **The price.** With the guards, 4 of 81 right answers of the second set come out worse: a question or a refusal where
  the answer was fine.

What the numbers do not show:

- **Not an error rate.** Each fault is applied as often as it fits a task, not as often as a real model makes it.
- **Not a blind test.** The faults were listed from the answer schema and from habits models are known for, after the
  guards had been written. Some rows are what a guard was made for. The second set was made the same way as the first,
  with its gaps already known.
- **The intervals are narrower than the evidence.** The runs of one fault share a few wordings: `small_talk`,
  `denies_the_plan` and `wrong_count` have one phrase each in a set. A row is closer to a handful of trials than to its
  number of runs, and `denies_the_plan` shows it.
- **…
  ship. The difference says what these checks do, not that the design is better than another.
- **No model and no real use.** No hosted model has been run through the tasks. No numbers from daily use are
  published: the bot keeps no count of guard firings. The false alarms are counted on right answers of the same making
  as the tasks, not on real replies.
- **No person wrote or checked the tasks.** Messages, plans, right answers and faults come from templates and a
  language model, and the subjects are invented. Real messages are messier.
- **One mistake at a time,** one person, one text message in a private chat. Photos, voice, groups and topics are not
  run.

The method, every row, the numbers before the fixes and one run of a real model are in
[evals/README.md](evals/README.md); [evals/results.json](evals/results.json) has every run, and a test fails when it
differs from a fresh one.

## What the bot does

- **Records** tasks, events, deadlines and notes from a message in free words, several in one message, with a receipt
  and …
- **Changes** on request: done, move, drop, rename, skip one occurrence of a routine. Each after «Да».
- **Answers** questions about the plan. The lines of the answer are drawn by code from the item numbers the model names.
- **Shows** the day and the week (`/day`, `/week`), and deadlines by week (`/dd`).
- **Reminds** when asked (…
  quiet hours and a daily limit of messages. Items with no date are never brought up by the bot itself.
- **Reads** voice messages with a local Whisper model, photos and PDF files with the chat model.
- **Syncs** dated items to an iCloud calendar over CalDAV, and gives a private calendar feed.
- **Hosts several people:** each has a database file of their own, asks for access and can export or delete everything.
- **A Mini App** inside Telegram for the day's plan and the settings. It is off until a port is set.


```bash
cp .env.example .env    # BOT_TOKEN from @BotFather, then the key of one model
uv run python -m planner
```

Send `/whoami` to the bot, put the id into `OWNER_ID` and start it again. With no group set, the private chat with
the bot is the whole planner. [docs/self-hosting.md](docs/self-hosting.md) has Docker, backups and the limits.


`LLM_ORDER` names the providers in order: `anthropic` (Claude Haiku 5.5 by default), `gigachat`, or `openai` for any
server with OpenAI's chat completions, a local one included:

```bash
LLM_ORDER=openai OPENAI_BASE_URL=http://localhost:11434/v1 OPENAI_MODEL=qwen2.5:3b uv run dayilik chat --live
```

From such a server the structured answer is asked for as a JSON schema, then as JSON, then by the prompt alone,
whichever the server takes; every answer is checked against the schema. A daily ceiling counts the calls of any provider.

**A 3B model connects and cannot plan.** One run of `qwen2.5:3b` through the same tasks is kept in the repository:
18 of 77 tasks right with the guards and 30 silent. It shows that the wiring works, not how the bot does with the model
it is used with. No hosted model has been run through the tasks, so there is no such number for the default model.


```bash
uv run pytest -q
uv run ruff check .
uv run python -m scripts.typecheck
uv run python -m scripts.pictures   # redraw the pictures of this page from the real output
```

A model answer in a test is scripted and Telegram is a fake that records what the bot sent, so the suite needs no key
and no network. The numbers, the tables, the printed trace and the pictures of this page are checked against their
sources by `tests/test_readme.py`.

## Limitations

- **Russian only.** The prompts, the guards' rules and every text of the bot are Russian.
- **One time zone.** `Europe/Moscow` is written into the prompts and the texts.
- **The guards are rules, not understanding.** They match verbs, days and values. A wording they do not know passes,
  as `denies_the_plan` shows.
- **No measured error rate.** The evaluation uses synthetic faults. How often a given model errs in use is not
  measured here.
- **A forwarded message is not marked as someone else's text** for the chat model. The defence is the …
  closed list of actions, not the prompt; a forward can still add an item or a reminder, both of which can be taken
  back ([docs/threat-model.md](docs/threat-model.md)).
- **With a hosted model, the message and two weeks of the plan leave the server** on every call. Card numbers and
  codes are masked first; names and addresses are not. The databases are not encrypted on disk.
- **Built around one person's use.** Some settings and help lines name integrations with the author's own accounts,
  which are not in this repository.

## Where the history comes from

This repository is a cleaned export of a private one, where the bot has been developed since 25 October 2026. The
commits keep their dates and their order. What differs from the private history:

- a commit message is cut to its subject line;
- the integrations with the author's own accounts, the design notes and the plans are left out;
- the tests and the deploy scripts appear only in their final version, on the day that version was written, so an old
  commit does not carry the tests it had;
- a comment or a Russian string of an old version is kept only where the final code still has it;
- some example words differ from the private ones on purpose.

So the history shows when each part was written, and an old commit may not run as it did.


- [docs/architecture.md](docs/architecture.md): the layers, the path of a message, the data, the tests.
- [docs/decisions.md](docs/decisions.md): the design decisions and what was not chosen.
- [docs/threat-model.md](docs/threat-model.md): forwarded instructions, the data that goes to a model, several people
  on one server.
- [docs/self-hosting.md](docs/self-hosting.md): a server of your own.
- [evals/README.md](evals/README.md): the evaluation in full.

MIT, see [LICENSE](LICENSE).
