# Design decisions

What was chosen, why, and what was not. Decisions 4 to 11 were written down on the day they were made, with what was
rejected then; the dates are those days. Decisions 1 to 3 are what the project started from: no record of them was
kept, and what stands under «not chosen» there is the reasoning of the design, not a history of attempts.

## 1. The model proposes, the code decides

The model's whole answer is one JSON object. It can name an action on an item, a read-only search of the history, or
lines to record. It has no function that writes. Code finds the item, validates the argument, writes, and tells the
person what was written.

- **Why:** a planner is only useful if it is trusted, and a model answer can be well formed and wrong: «Перенёс» with
  nothing moved, the right day of the wrong year. A wrong date found a week later costs more than a button press now.
- **Not chosen:** *tools that write*, called by the model in a loop. Every write would have to be checked again after
  the fact, and one call would no longer be one answer. *The model writes the confirmation.* Then the confirmation is
  a second thing that can be wrong; a receipt built from the written rows cannot disagree with them.

## 2. Undo for new items, «Да» for changes

A new item is recorded at once, with a receipt and «Не то» under it. A change of an item that exists (done, move,
drop, rename), a setting or a remembered fact waits for «Да».

- **Why:** adding is the common case and is cheap to take back. A changed or dropped item is harder to notice and to
  restore from memory.
- **Not chosen:** *«Да» for everything:* a tap for each line makes writing to the bot slower than writing to a notes
  app. *Nothing asked:* a wrong item moved by a model's guess is the costly mistake.

## 3. Guards are rules in code, not a second model

A wrong answer is caught by a plain function over the message, the answer and the plan: are the words of the title in
the line, is this date in the past with no year said, does the text claim a deed with no action behind it.

- **Why:** a rule is a few lines, has an example that is a test, costs no call and fails the same way every time, so
  its blind spots can be counted. The evaluation counts them.
- **Not chosen:** *a model that judges each answer.* It doubles the calls on every message, and it is the same kind of
  thing as what it checks: it can pass a false claim in a new wording. It was not tried. The evaluation could run one
  through the same tasks, and that comparison has not been made.
- **The price:** the rules know Russian wordings. A phrase they have not seen passes, and a true sentence that looks
  like a claim is refused. Both are measured: the `denies_the_plan` row and the right answers made worse.

## 4. One request a message, with three exceptions (10 November 2026)

At first a message was one intent: with an action and news in it, the action was asked and the news was named as not
recorded. That was relaxed for `done`, `drop` and `skip`: «закрой отчёт и добавь созвон» asks about the first and
records the second with its own receipt. For `move`, a setting and a fact the first rule stays.

- **Why:** the person was told «Второе не записал» and then sent the second thing in a message of its own every time.
  For a move the rule stays, because news beside a move is nearly always the move told twice.
- **Not chosen:** *a list of steps in one answer.* It is a larger schema, and every step needs its own question,
  receipt and undo. *The rule kept as it was:* the complaint would stay.
- **The price** shows in the evaluation: three right answers of each set come out worse for it, all of them «move this
  and add that».
- **Think again when** answers get a list of steps, or twins of the action slip into the plan often.

## 5. Lists in an answer are drawn by code (1 November 2026)

To «что на неделе?» the model answers with one sentence and the numbers of plan lines. Code draws those lines, with
their dates and links, the way the `/day` and `/dd` commands do.

- **Why:** a model that retells a plan renames things and shifts dates.
- **Not chosen:** *the model picks a function with parameters* (classes on a date, deadlines of a subject): with no
  data in front of it, it cannot answer «what comes after physics». *The model writes the lines or the HTML:* the
  errors of retelling stay.
- **What stays open:** which numbers the model picks is not checked. The evaluation shows it: a wrong item listed or
  a wrong count passes.

## 6. Nothing about items with no date, unless asked (1 November 2026)

The morning plan, the evening review, the deadline warnings and the reminders read dated items only. An item with no
date is in `/dd`, on the board and in answers to a direct question.

- **Why:** the author's rule: what has no deadline is not reminded of. A weekly list of items «hanging with no date»
  existed; it was switched off that day and removed two days later.
- **Removed with it:** the draft of the week no longer puts undated items on a free day.

## 7. One hosted model, others behind one interface (3 November 2026)

The bot is run with Claude Haiku 5.5. GigaChat stays in the code and off. In December a provider for any server with
OpenAI's chat completions was added, for local models.

- **Why Haiku:** cheap enough to answer every message, structured output by a JSON schema, and a cached system prompt.
- **Not chosen:** *Claude alone, with no other provider in the code:* no way back when it is down. *Routing by kind of
  task* between models. *A gateway between the bot and the provider:* one more company that processes the text of the
  messages.
- **Think again when** a local model passes the evaluation's tasks. A 3B model does not.

## 8. Other people are guests of one process (14 November 2026)

One bot and one process serve several people. Each has a context and a database file of their own, and gets in by a
request the operator approves.

- **Why:** a feature is written once, and one deploy and one backup serve everyone.
- **Not chosen:** *an instance of the bot per person:* nobody needed one, and it doubles the deploys and the secrets.
  *Both ways at once:* every feature would have to work twice.
- **The price:** the operator of the server can technically read every database on it. The
  [threat model](threat-model.md) says what is done about it and what is not.
- **Think again when** someone needs the bot without the operator: their own token and their own machine.

## 9. A feature is a plugin in the same process (20 November 2026)

A service for one person is written as a folder under `planner/features` with its data behind the person's context,
so it can later be switched on for others.

- **Not chosen:** *a separate process with an API:* quiet hours, the daily limit, the journal and `/undo` would have to
  be reached through a proxy, and a small server would run a second container. *A separate bot per service:* a second
  entry and a second database for one person.

## 10. Deploy once a night (7 November 2026)

A push only queues a commit. The server deploys the newest commit with a green CI inside one night window, and the
commits that change behaviour carry one plain line for the user, which the bot sends in the morning.

- **Why:** the bot is in daily use, and many deploys a day made it worse to live with: behaviour changed under the
  user with no word of it.
- **Not chosen:** *a model summarises the changes on the server:* a paid call in a deploy script, and nobody checks
  the text before it is sent. *Running the tests on the server each night:* false failures on one small CPU.

## 11. Entry by invitation only (5 December 2026)

- **Why:** other people's data would sit on the author's server and go out under the author's API key, and the legal
  side of that for strangers is not answered.
- **Not chosen:** opening the entry now and sorting it out later.
