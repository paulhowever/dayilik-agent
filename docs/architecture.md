# Architecture

One Python process: a Telegram bot on long polling, a scheduler for the timed messages, and an optional web server for
the Mini App. Python 3.12, aiogram 3, SQLite through aiosqlite, APScheduler, httpx. Why it is built this way is in
[decisions.md](decisions.md); what can go wrong is in [threat-model.md](threat-model.md).

## The layers

| folder | what lives there |
|---|---|
| `planner/bot` | aiogram handlers and middleware: Telegram in, calls into the services, Telegram out |
| `planner/services` | the core: intake, the chat assistant, capture, the actions, reminders, access, the trace |
| `planner/features/<name>` | plugins: the plan board, links, media, memory, the timed messages, the timetable, study |
| `planner/guards` | the checks on a model's answer, and their registry |
| `planner/llm` | the providers, the answer schemas, redaction on the way out, made-up answers for the demo |
| `planner/repo` | every SQL statement: items, the journal, settings, dialog turns, users |
| `planner/text` | pure helpers with no I/O: dates, Russian grammar, HTML, links |
| `planner/webapp` | the Mini App: a small HTTP server and static files |
| `evals` | the tasks, the faults and the runner of the evaluation |

Two rules hold the layers apart, and a test checks them on every run (`tests/test_layers.py`): the core never imports a
feature, and a feature imports another feature only when the pair is on a short list. A feature reaches the core
through hooks it registers at start and through an event bus.

## The path of a message

1. **Middleware,** in order: a counter of updates in flight (for a clean stop), a filter of updates seen before
   (Telegram sends a copy after a timeout), access (who is this, and which database is theirs), a filter of chats the
   bot does not read, a counter of command names.
2. **Routing.** A slash command goes to its handler and never reaches a model. A text goes to `services/chat.py`,
   where code looks first: an answer to a question the bot asked, a reply to a receipt or a card, a reminder phrase.
3. **One model call** (`services/assistant.py`). The prompt has the profile, the remembered facts, 14 days of the plan
   and the open lists as numbered lines, the last notes, the last six turns of the talk within three hours, and the
   message. The answer is JSON of one schema: `text`, `refs` (numbers of plan lines), `action` and `action_arg`,
   `capture` (yes, maybe, no) with `capture_lines`.
4. **Guards on the answer** (`planner/guards`). A text that claims a deed while no action is proposed is replaced; a
   text that states a day the plan does not have stays, with a line under it that says how the plan stands; a second
   request in the message that the answer drops is named to the person.
5. **Three ways on:**
   - *A question:* the text goes out, with the lines of the items it names drawn by code from `refs`.
   - *News to record* (`capture` yes): `services/capture.py` sends the lines through the intake. A second model call
     (`services/parse.py`) turns them into items: type, title, date, time, importance. The parse guards correct
     values (a date of last year, the minute of sending taken for an hour, a reworded title) or ask. Items are
     written, and the receipt is built from the rows written. With `capture` maybe, the answer gets a «📌 В план»
     button and nothing is written before the press. When the person edits a message whose news is recorded, the
     lines are asked anew and its items are updated or dropped with no question; the receipt shows the result in
     place (`services/capture_edits.py`).
   - *An action on an item* (`services/chat_actions`): the model names one of nine kinds and its argument. Code finds
     the item, validates the argument and sends a question with «Да / Нет». The press applies it.
6. **The journal.** Every write to an item goes through `services/actions.py` together with a journal row (action, item,
   before, after, group) in the same transaction. `/undo` reverts the latest group and refuses when the item has
   changed since.
7. **The trace** (`services/trace.py`) keeps what happened on the way: the route, each model call with its duration,
   the proposal, the guards that fired, the journal rows, the reply. `/why` tells it to the owner in Russian;
   `dayilik trace` prints it in a terminal. It holds the words of the message, so it is made for the owner's messages
   only, stays in memory, lasts a day at most (the last 50) and is gone at a restart.

A model call can fail. The providers of `LLM_ORDER` are tried in order under one deadline; a JSON answer that does not
fit the schema is asked for once more. With no provider left, or past the daily ceiling of calls, a message is kept as
one undated item with its text as the title.

## The guards

`planner/guards/registry.py` is a list. A guard is registered with a decorator that says whether it *corrects* a value
or *refuses* an answer (`unlike_the_plan` only adds a line under it), with one line of purpose and one example. The
registry notes the firings of one message for the trace (nothing counts them over time), and has `off()`, which the
evaluation uses to run the same answer through the same code without them. A guard can be one line; the rules it calls
may sit in a service, as `services/plan_check.py` does behind `unlike_the_plan`. `tests/test_guards.py` has the examples
as tests.

## Data

- **One SQLite file per person:** `data/users/<id>/planner.db`, in WAL mode. Tables for items, the journal, settings,
  dialog turns, reminders, receipts of recorded news, and the log of who looked into the file.
- **A shared file** `data/common.db`: who has access, the requests for it, which chat is whose.
- **Migrations** are a list in `planner/migrations.py`, applied at start to each file.
- **Housekeeping** removes old rows nightly: dialog turns after 7 days, receipts of recorded news after 90.

## The timed messages

APScheduler runs the morning plan, the evening review, the weekly summary and the reminders. Every outgoing message
passes one gate (`services/notify.py`): quiet hours (23:30 to 08:00 by default; a message is held until they end), a
daily limit, and the person's own mutes. The limit never cuts the morning plan and the evening review. Answers to the
person's own messages do not pass the gate. Items with no date are never brought up by the bot itself.

## The terminal

`dayilik chat` builds the same dispatcher over a fake Telegram and a temporary database, and feeds it lines from the
keyboard. Without a key the model is `planner/llm/recorded.py`: a file of answers made up for a few demo messages, in the shape
a model gives them, and a fixed clock. `dayilik eval` uses the same dispatcher with scripted answers. So the demo, the evaluation and the bot run
the same handlers; only the model and Telegram are replaced.

## Tests

`uv run pytest -q` runs offline: no key, no network, no Telegram. Model answers are scripted, Telegram is a fake that
records what the bot sent, the clock is set by the test. The order is random on every run and the seed is printed.
`uv run python -m scripts.typecheck` runs pyright and fails on an error that is not in the committed baseline.
