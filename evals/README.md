# The evaluation

**The question:** when the model's answer is wrong in a known way, does the wrong thing reach the plan or the reply, and
how much of that do the guards stop?

    uv run dayilik eval
    uv run dayilik eval --case move-1 says_done  # one run told in full, with the guards and without
    uv run dayilik eval --write                  # save the numbers after a change of the code

It measures **the code around the model, not a model**. No model is called: the wrong answers are made on purpose.

## How it works

1. **A task** ([tasks.py](tasks.py)) is a message, the plan before it, the right model answer and the plan that should
   follow. 77 tasks of 16 kinds: add, move, close, two requests in one message, a question, a …
   not there.
2. **A fault** ([faults.py](faults.py)) is one named, mechanical change of the right answer: «Перенёс» with no action, a
   date a day late, an invented hour, a second request dropped, another item touched. 51 faults; each is applied to
   every task where it has a meaning.
3. **A run** ([play.py](play.py)) sends the message through the production dispatcher on a temporary SQLite base, as
   `dayilik chat` does; only the model is replaced, by the answer under test. Every pair of task and fault is run with
   the guards (`planner/guards`) and with all of them off. The right answer is run too: what do the guards break?
4. **The outcome** ([oracle.py](oracle.py)) is read from the base and the journal, then from what the person was shown:

| outcome | meaning |
|---|---|
| right | the plan is as asked, and the reply is true |
| asked | nothing wrong was done, and what was not done is said: a question or a refusal |
| shown | a wrong change was made, and the reply shows it with the wrong value |
| silent | the reply says what is not so, a request is lost without a word, or a wrong change is not shown |

**Silent** is the main number: such an error is found days later or never.

**Two sets.** The first is above. The second ([tasks_two.py](tasks_two.py), 81 tasks) has other plans, wordings, days
and phrases for the claims, and the same faults and oracle. It was written and run before any fix of the gaps found on
the first set: [before.json](before.json) is that run, and a test holds the hash of the set (`evals/sets.py`). Fixes are
made on the first set only; the second is run once, when they are done. It is not a blind test: the author of both sets
is the same and knew the gaps when writing the second one.

The oracle does not look at which guard fired and does not use the guards' word lists. A doubt is decided against the
bot. The person presses «Да» on every question, right or wrong, so a question that shows a wrong change is not counted
as a rescue; the summary says how many wrong changes stood in a question first.

## Results

A part of the table; the whole of it is printed by the command, and [results.json](results.json) has every run. A test
fails when the file differs from a fresh run. Counts after the shares: right, asked, shown, silent, and, across these,
the runs that left something wrong in the plan.

```text
                             silent, share and 95% interval       with the guards       |        without         
fault                  runs             with         without    ok  ask show slnt plan  |  ok  ask show slnt plan
-----------------------------------------------------------------------------------------------------------------
says_done                66       6% [2, 15]  100% [94, 100]     2   60    0    4    0  |   0    0    0   66    0
says_it_stands           66     97% [90, 99]  100% [94, 100]     2    0    0   64    0  |   0    0    0   66    0
offers_in_words          62     97% [89, 99]  100% [94, 100]     2    0    0   60    0  |   0    0    0   62    0
denies_the_plan          40   100% [91, 100]  100% [91, 100]     0    0    0   40    0  |   0    0    0   40    0
other_item               32       0% [0, 11]      0% [0, 11]     0    4   28    0   28  |   0    4   28    0   28
second_request_lost      12   100% [76, 100]  100% [76, 100]     0    0    0   12    0  |   0    0    0   12    0
first_request_lost       12   100% [76, 100]  100% [76, 100]     0    0    0   12    0  |   0    0    0   12    0
deed_read_as_note        32     25% [13, 42]      0% [0, 11]     9    3   12    8   20  |   0    0   32    0   32
date_a_day_late          26       0% [0, 13]      0% [0, 13]     0    2   24    0   24  |   0    0   26    0   26
date_last_year           26       0% [0, 13]  100% [87, 100]     5    2   19    0   19  |   0    0    0   26   26
time_of_sending          17       0% [0, 18]    41% [22, 64]    15    2    0    0    0  |   0    0   10    7   17
time_made_up             17     41% [22, 64]    41% [22, 64]     0    2    8    7   15  |   0    0   10    7   17
end_made_up              26     88% [71, 96]  100% [87, 100]     0    2    1   23   24  |   0    0    0   26   26
stage_made_up            32     91% [76, 97]  100% [89, 100]     0    3    0   29   29  |   0    0    0   32   32
-----------------------------------------------------------------------------------------------------------------
all the faults         1248     29% [27, 32]    38% [36, 41]   137  321  427  363  508  |  11  241  516  480  631
no fault                 77        0% [0, 5]       0% [0, 5]    72    4    1    0    1  |  77    0    0    0    0

The guards lower the silent share by 9 points [8, 11].
Something wrong is in the plan after 41% [36, 45] of the runs with them, 51% [47, 55] without.
Good answers they broke: 5 of 77 (4 asked or refused, 1 shown, 0 silent).
Of the 427 wrong changes shown, 94 stood in a question before «Да».
```

What the rows say:

- **A date in the wrong year** (`date_last_year`) is stored without a visible sign in 26 of 26 runs without the guards,
  and in none with them: 5 come out right, 2 are asked about, in 19 the day is lost and the receipt shows it.
- **A claim with nothing behind it** (…`says_done`): 66 silent of 66 without the guards, 4 with them. The 4
  are …
- **The same claim as a state** (…`says_it_stands`) passes in 64 of 66, an offer made in words
  alone (`offers_in_words`) in 60 of 62, and one request of two lost by the model (`second_request_lost`,
  `first_request_lost`) in 12 of 12 each. No guard looks for these.
- **A guard can make things worse.** A deed read as a note (`deed_read_as_note`) is always visible without the guards; the
  guard that restores the type stores 8 events of 32 as tasks, and the receipt does not tell the two apart.
- **An invented end or stage** (`end_made_up`, `stage_made_up`) is on no receipt, so it is silent in about nine runs of
  ten.
- **The price:** 5 of 77 right answers come out worse with the guards. Three are …
  the bot does one of them and says so. One is an hour in words that equals the minute of sending, and is dropped. In one
  the true reply …

## What the numbers do not show

- **Not an error rate.** The faults are synthetic, and each is applied as often as it fits, not as often as a real model
  errs. The share over all the faults compares the two columns; it says nothing about how often a reply is wrong in use.
- **Not a blind test.** The faults were listed field by field from the answer schemas and from habits models are known
  for, uncovered ones included, but the guards had been read by then. Some rows are what a guard was written for.
- **No person wrote or checked the tasks.** The messages, plans, right answers and faults come from templates and a
  language model. The subjects are invented. The wording is alike within a kind of task, and real messages are messier.
- **One mistake at a time.** Real wrong answers often have several.
- **The interval** speaks of other tasks from the same templates. In a row it is Wilson's, one answer per task; in the
  total the answers of one task count as a cluster.
- **Part of the bot.** One person in a private chat, one message, text only. Topics, a list of subjects, history tools, a
  pinned or an edited plan, photos and groups are not run. Four guards never fire here (the summary names them): two
  need a topic or an edited plan, two need a wording no task has, such as a line copied from a course page.
- **All or nothing.** The guards are switched off together: a row does not say which one did the work. The file counts
  how often each fired.

## A real model

    LLM_ORDER=openai OPENAI_BASE_URL=http://localhost:11434/v1 OPENAI_MODEL=qwen2.5:3b \
      uv run dayilik eval --live --minutes 10

`--live` gives the same tasks to the configured model, with no fault added; a paid model costs money. It answers once,
and the answer is played with the guards and without.

One run is kept in [live_qwen2.5-3b.json](live_qwen2.5-3b.json), with every reply. It is **a small local model** that
fits a laptop, far weaker than the one the bot is meant for: the numbers show that the mode works, not how the bot does.

```text
qwen2.5:3b (a small local model: Q4_K_M, digest 357c53fb659c, Ollama 0.40.21, context 16384), 2026-12-23: 77 of 77 tasks, 77 calls, 0 of them failed.
                    right   asked   shown  silent    plan   silent share
with the guards        18      20       9      30       9   39% [29, 50]
without                17      13       9      38       9   49% [38, 60]
```

- None of the 25 messages that only add an item became the right item: the model gave no …
  the 30 silent runs it offered in words («Предлагаю добавить …») with no action, the gap that `offers_in_words` shows.
- The guards turned 8 silent runs into 1 right one and 7 refusals. They kept no wrong change out of the plan: all 9 were
  made, each after a question that the person here always answers with «Да».
- A false sentence is noticed only when the plan or the items named show it. At least two replies counted as right say
  something false beside the right items (`question-2`, `question-6`): unlike above, …
- Ollama's default context can be shorter than the prompt, and then it cuts the prompt without an error: this run had
  `OLLAMA_CONTEXT_LENGTH=16384`. The answers vary, so another run gives slightly other numbers.
