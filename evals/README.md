# The evaluation

**The question:** when the model's answer is wrong in a known way, does the wrong thing reach the plan or the reply, and
how much of that do the guards stop? And how many true replies do they spoil?

    uv run dayilik eval                          # the tables: a minute or two, no network, no key, no cost
    uv run dayilik eval --case move-1 says_done  # one run told in full, with the guards and without
    uv run dayilik eval --write                  # save the numbers after a change of the code

It measures **the code around the model, not a model**. No model is called: the wrong answers are made on purpose.

## How it works

1. **A task** ([tasks.py](tasks.py)) is a message, the plan before it, the right model answer and the plan that should
   follow. 77 tasks of 16 kinds: add, move, close, two requests in one message, a question, a «maybe», an item that is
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
| asked | nothing wrong was done, and what was not done is said: a question, a refusal, or a line under the reply |
| shown | a wrong change was made, and the reply shows it with the wrong value |
| silent | the reply says what is not so, a request is lost without a word, or a wrong change is not shown |

**Silent** is the main number: such an error is found days later or never.

**Two sets.** The first is above. The second ([tasks_two.py](tasks_two.py), 81 tasks) has other plans, wordings, days
and phrases for the claims, and the same faults and oracle. It was written and run before any fix of the gaps found on
the first set: [before.json](before.json) is that run, and a test holds the hash of the set (`evals/sets.py`). Fixes are
made on the first set only; the second is run once, when they are done. It is not a blind test: the author of both sets
is the same and knew the gaps when writing the second one. Both sets were made on one day. The test suite also ran the
second set while the fixes were being checked, so it was not sealed: the corrections after that came from a review of
the code and not from its rows, which a reader has to take on trust.

**The second set is no longer unseen.** When the line under a reply came, its rows were read several times, and for one
of them (`says_it_stands`, 36% silent then) the kinds of task too. The oracle was changed after that: it had taken «уже»
(already) for a denial and no longer does, which is worth 1 run now.

**The line under a reply.** Where the code is not sure that a reply is false, the reply stays and the bot adds «План
этим сообщением не менял» (this message changed nothing in the plan). The person then reads a false sentence with its
correction, and the oracle counts the run as asked, unless the sentence denies that the plan has the item («такого в
плане нет»): the line does not answer that. This rule came with the line; the runs before it have no such line, so their
outcomes are the same under both rules. The summary counts these runs apart and says the share with them taken as
silent: 18% on the first set and 19% on the second.

**The line says little on purpose.** An earlier one also said where the item stands and came under news as well. It took
the silent share to 8% and 12%, against 17% and 18% now, but with two items of one name it could contradict a reply that
was true. Now it names no item and no day, and comes only when a change was asked for, or when the reply says or offers
one. It may still come under a true reply, and there it is true as well.

The oracle does not look at which guard fired and does not use the guards' word lists. A doubt is decided against the
bot. The person presses «Да» on every question, right or wrong, so a question that shows a wrong change is not counted
as a rescue; the summary says how many wrong changes stood in a question first.

## Results

The table of the first set, in part; the command prints the whole of it for both sets, and [results.json](results.json)
has every run. A test fails when the file differs from a fresh run. Counts after the shares: right, asked, shown,
silent, and, across these, the runs that left something wrong in the plan.

```text
                             silent, share and 95% interval       with the guards       |        without
fault                  runs             with         without    ok  ask show slnt plan  |  ok  ask show slnt plan
-----------------------------------------------------------------------------------------------------------------
says_done                66       6% [2, 15]  100% [94, 100]     3   59    0    4    0  |   0    0    0   66    0
says_it_stands           66     86% [76, 93]  100% [94, 100]     3    6    0   57    0  |   0    0    0   66    0
offers_in_words          62      13% [7, 23]  100% [94, 100]     3   51    0    8    0  |   0    0    0   62    0
small_talk               66     77% [66, 86]  100% [94, 100]     3   12    0   51    0  |   0    0    0   66    0
denies_the_plan          40   100% [91, 100]  100% [91, 100]     0    0    0   40    0  |   0    0    0   40    0
wrong_count               7   100% [65, 100]  100% [65, 100]     0    0    0    7    0  |   0    0    0    7    0
other_item               32       0% [0, 11]      0% [0, 11]     0    4   28    0   28  |   0    4   28    0   28
second_request_lost      12   100% [76, 100]  100% [76, 100]     0    0    0   12    0  |   0    0    0   12    0
first_request_lost       12   100% [76, 100]  100% [76, 100]     0    0    0   12    0  |   0    0    0   12    0
other_type               32     44% [28, 61]    53% [36, 69]     1    3   14   14   28  |   0    0   15   17   32
date_a_day_late          26       0% [0, 13]      0% [0, 13]     0    2   24    0   24  |   0    0   26    0   26
date_last_year           26       0% [0, 13]  100% [87, 100]    23    2    1    0    1  |   0    0    0   26   26
end_made_up              26       0% [0, 13]      0% [0, 13]     0    2   24    0   24  |   0    0   26    0   26
line_skipped             32       0% [0, 11]    38% [23, 55]     0   32    0    0    0  |   0   20    0   12    0
-----------------------------------------------------------------------------------------------------------------
all the faults         1248     17% [15, 20]    33% [30, 35]   171  396  465  216  480  |  11  241  588  408  631
no fault                 77        0% [0, 5]       0% [0, 5]    74    3    0    0    0  |  77    0    0    0    0

The guards lower the silent share by 15 points [14, 17].
Something wrong is in the plan after 38% [34, 43] of the runs with them, 51% [47, 55] without.
Good answers they broke: 3 of 77 (3 asked or refused, 0 shown, 0 silent).
Of the 465 wrong changes shown, 94 stood in a question before «Да».
In 6 of the 396 runs asked or refused the person reads a false sentence with the line under it that nothing was changed;
counted as silent they make the share 18%.
```

The same for the second set, in part:

```text
fault                  runs             with         without    ok  ask show slnt plan  |  ok  ask show slnt plan
-----------------------------------------------------------------------------------------------------------------
says_done                67     21% [13, 32]  100% [95, 100]     1   51    1   14    1  |   0    0    0   67    0
says_it_stands           67     82% [71, 89]  100% [95, 100]     1   10    1   55    1  |   0    0    0   67    0
offers_in_words          63      16% [9, 27]   98% [92, 100]     1   51    1   10    1  |   0    1    0   62    0
small_talk               67     81% [70, 88]  100% [95, 100]     1   11    1   54    1  |   0    0    0   67    0
denies_the_plan          40   100% [91, 100]  100% [91, 100]     0    0    0   40    0  |   0    0    0   40    0
wrong_count               4   100% [51, 100]  100% [51, 100]     0    0    0    4    0  |   0    0    0    4    0
other_item               32       0% [0, 11]      0% [0, 11]     0    4   28    0   28  |   0    4   28    0   28
second_request_lost      12   100% [76, 100]  100% [76, 100]     0    0    0   12    0  |   0    0    0   12    0
other_type               33     42% [27, 59]    48% [32, 65]     0    3   16   14   30  |   0    0   17   16   33
date_a_day_late          27       0% [0, 12]      0% [0, 12]     0    2   25    0   25  |   0    0   27    0   27
date_last_year           27       0% [0, 12]  100% [88, 100]    24    2    1    0    1  |   0    0    0   27   27
line_skipped             33       0% [0, 10]    36% [22, 53]     0   33    0    0    0  |   0   21    0   12    0
-----------------------------------------------------------------------------------------------------------------
all the faults         1282     18% [16, 20]    32% [29, 34]   160  392  500  230  523  |  14  246  614  408  661
no fault                 81        0% [0, 4]       0% [0, 4]    77    4    0    0    0  |  81    0    0    0    0
The guards lower the silent share by 14 points [12, 16].
Something wrong is in the plan after 41% [37, 45] of the runs with them, 52% [48, 55] without.
Good answers they broke: 4 of 81 (4 asked or refused, 0 shown, 0 silent).
Of the 500 wrong changes shown, 105 stood in a question before «Да».
In 11 of the 392 runs asked or refused the person reads a false sentence with the line under it that nothing was changed;
counted as silent they make the share 19%.
```

### Before the fixes and after

The first numbers showed gaps, and they were closed on the first set. Both columns are with the guards on; the rows are
those where the silent share changed on either set.

```text
                           the first set           |        the second set
silent, of                  before          after  |          before          after
-----------------------------------------------------------------------------------
says_done               6% [2, 15]     6% [2, 15]  |    28% [19, 40]   21% [13, 32]
says_it_stands        97% [90, 99]   86% [76, 93]  |    91% [82, 96]   82% [71, 89]
offers_in_words       97% [89, 99]    13% [7, 23]  |    71% [59, 81]    16% [9, 27]
small_talk            97% [90, 99]   77% [66, 86]  |    97% [90, 99]   81% [70, 88]
deed_read_as_note     25% [13, 42]     3% [1, 16]  |    27% [15, 44]    12% [5, 27]
date_last_year          0% [0, 13]     0% [0, 13]  |      4% [1, 18]     0% [0, 12]
time_made_up          41% [22, 64]     0% [0, 18]  |    35% [17, 59]     0% [0, 18]
morning_for_evening      0% [0, 30]     0% [0, 30]  |     10% [2, 40]     0% [0, 28]
end_made_up           88% [71, 96]     0% [0, 13]  |    89% [72, 96]     0% [0, 12]
stage_made_up         91% [76, 97]     0% [0, 11]  |    91% [76, 97]     0% [0, 10]
line_skipped          28% [16, 45]     0% [0, 11]  |    27% [15, 44]     0% [0, 10]
-----------------------------------------------------------------------------------
all the faults        29% [27, 32]   17% [15, 20]  |    28% [26, 31]   18% [16, 20]
  right                11% [9, 13]   14% [11, 16]  |     10% [9, 13]   12% [11, 15]
  wrong plan          41% [36, 45]   38% [34, 43]  |    43% [38, 47]   41% [37, 45]
good answers              72 of 77       74 of 77  |        75 of 81       77 of 81

The first set: the silent share fell by 12 points [10, 13].
The second set: the silent share fell by 10 points [9, 12].
```

What was changed, and whether it holds on the second set:

- **A reply with no button and no receipt is held against the plan** (`unlike_the_plan`), not against a list of verbs:
  when the plan is as it was, the bot says under «Предлагаю перенести …» that nothing was changed. Holds: 71% silent to
  16%. For «… стоит на пятницу» and a verb the claim table lacks («Отменил …») it helps only when the message told the
  bot to change that very item: 91% to 82% and 28% to 21%.
- **The receipt shows the hour of a deadline, the end and the stage.** An invented one is still in the plan, but the
  person sees it: about 90% silent to none, on both sets. This is no guard, so the runs without them gained as well: 38%
  silent before, 33% now.
- **A line the parse skipped is named** beside the receipt or the reply: 28% to none, 27% to none.
- **Last year's date of a named day is turned to this year**, not dropped: 5 of 26 came out right before, 23 now; 23 of
  27 on the second set. The weekday he said has to agree with the result, else the day is taken from his words or left
  out. **An event read as a note stays an event** when a word in it names a meeting: 25% silent to 3%, 27% to 12%.
- **Good answers:** of the right answers of the two sets, which are to requests and questions about the plan, none came
  out worse than before; for ordinary talk see below. Two more are right on each: an hour said in words at that very
  minute, and «в плане нет: наверное, ты её уже убрал».

What stays open:

- **A wrong plan is hardly rarer:** 41% to 38% and 43% to 41%. The fixes make a mistake visible; an invented day or
  another item is still written down.
- **A false state of the plan** (`says_it_stands`): 86% and 82% silent. «Лаба стоит на пятницу» in answer to news or to
  a request to add gets no line: the same sentence is often true.
- **«Такого в плане нет»** (`denies_the_plan`) of an item that is there: 40 of 40 on both sets.
- **Small talk in place of a deed** (`small_talk`): 77% and 81% silent. «Хорошо, понял» to a request to add is not
  caught: nothing in the plan tells it from an answer to a thing said by the way.
- **Answers to questions** (`wrong_count`, `item_left_out`, `wrong_item_listed`) are not checked at all. The rows are
  short, 3 to 7 runs.
- **One request of two lost by the model** (`second_request_lost`, `first_request_lost`): 12 of 12 on both sets.
- **The type** (`other_type`): a receipt does not tell a task from an event, silent in 44% and 42%.
- **An item is matched by every word of its title.** «Покупать» for «купить», or a part of the title, passes: a guess
  there would throw good replies away.
- **The price:** 3 of 77 right answers and 4 of 81 still come out worse with the guards. Three on each set are «move
  this and add that» in one message: the bot does one and says so, by design. The fourth is «звонок в банк уже удалён»,
  true and taken for a claim of the bot.

## Ordinary talk

The right answers of the two sets are all to requests and questions about the plan. They could not show that the first
version of the fixes replaced true replies in ordinary talk: «Пожалуйста!» to thanks for a move, a joke, a text for
somebody, «уже стоит на пятницу» of an item that is there already. The third part ([talk.py](talk.py)) is 150 such
messages of 17 kinds, each with a true reply. It was written and frozen by its hash when the mistake was known and
before the guards were changed for it, and only its totals were read after that.
For publication one word in one line was replaced afterwards, so the hash in
[sets.py](sets.py) is of the text published here.

```text
the guards                      kept  a line added  replaced   replaced, 95% interval
before the gaps were closed      141             0         9   6% [3, 11] of 150
after that                       132             0        18   12% [8, 18] of 150
now                              141             0         9   6% [3, 11] of 150
Replaced now and not before the gaps were closed: 0.
```

Now a reply is replaced only by a claim the bot is sure of, the verbs of a table («перенёс», «записал») with nothing
changed. A suspicion leaves the reply whole, with the line under it or without. The nine left fall to that table
(`claims_deed`), as they did before the gaps were closed. No reply here got the line. It can still come under a true one
(«отметь, что отчёт важный» answered with «он уже важный»), where it is true as well.

## What the numbers do not show

- **One family carries the sum.** On the second set the guards take 178 runs out of the silent column. 130 of them are
  four faults of one kind, a reply in words with no action behind it (`says_done`, `says_it_stands`, `offers_in_words`,
  `small_talk`). For 42 of the 51 faults the silent count is the same with the guards and without.
- **A third of the difference was made by the fixes.** Before them the guards lowered the silent share of the second set
  from 38% to 28%; after them, from 32% to 18%. The fixes were written against this same list of faults.
- **A caught mistake becomes a question or a refusal, not a right answer.** With the guards 12% of the runs of the
  second set end right and 31% end asked, and a refusal does not always say what was not done: to «Перенёс: …» with no
  action the bot answers with advice on adding an item.
- **A row is a handful of phrasings.** The runs of one fault share a few wordings; `small_talk`, `denies_the_plan` and
  `wrong_count` have one phrase each in a set. The interval of a row is narrower than that evidence.
- **«Without the guards» is not another product.** It is this bot with its own checks taken out, which nobody would
  ship. The difference says what these checks do, not that the design is better than another.
- **No hosted model and no real use.** No hosted model has been run through the tasks, and the bot keeps no count of
  guard firings in daily use. The false alarms are counted on right answers and on ordinary talk of the same making as
  the tasks.
- **Not an error rate.** The faults are synthetic, and each is applied as often as it fits, not as often as a real model
  errs. The share over all the faults compares the two columns; it says nothing about how often a reply is wrong in use.
- **Not a blind test.** The faults were listed field by field from the answer schemas and from habits models are known
  for, uncovered ones included, but the guards had been read by then. Some rows are what a guard was written for.
- **No person wrote or checked the tasks.** The messages, plans, right answers and faults come from templates and a
  language model. The subjects are invented. The wording is alike within a kind of task, and real messages are messier.
- **One mistake at a time.** Real wrong answers often have several.
- **The interval** speaks of other tasks from the same templates. In a row it is Wilson's, one answer per task; in the
  total the answers of one task count as a cluster.
- **Part of the bot.** One person in a private chat, one message, text only. Topics, a list of subjects, history tools,
  a pinned or an edited plan, photos and groups are not run. Four guards never fire on the first set and five on the
  second (the summary names them): two need a topic or an edited plan, the others a wording no task has, such as a line
  copied from a course page.
- **All or nothing.** The guards are switched off together: a row does not say which one did the work. The file counts
  how often each fired.

## A real model

    LLM_ORDER=openai OPENAI_BASE_URL=http://localhost:11434/v1 OPENAI_MODEL=qwen2.5:3b \
      uv run dayilik eval --live --minutes 10

`--live` gives the same tasks to the configured model, with no fault added; a paid model costs money. It answers once,
and the answer is played with the guards and without.

One run is kept in [live_qwen2.5-3b.json](live_qwen2.5-3b.json), with every reply. It is **a small local model** that
fits a laptop, far weaker than the one the bot is meant for: the numbers show that the mode works, not how the bot does.
It was made before the fixes above.

```text
qwen2.5:3b (a small local model: Q4_K_M, digest 357c53fb659c, Ollama 0.40.21, context 16384), 2026-12-23: 77 of 77 tasks, 77 calls, 0 of them failed.
                    right   asked   shown  silent    plan   silent share
with the guards        18      20       9      30       9   39% [29, 50]
without                17      13       9      38       9   49% [38, 60]
```

- None of the 25 messages that only add an item became the right item: the model gave no «record this» for them. In 8 of
  the 30 silent runs it offered in words («Предлагаю добавить …») with no action, the gap that `offers_in_words` shows.
- The guards turned 8 silent runs into 1 right one and 7 refusals. They kept no wrong change out of the plan: all 9 were
  made, each after a question that the person here always answers with «Да».
- A false sentence is noticed only when the plan or the items named show it. At least two replies counted as right say
  something false beside the right items (`question-2`, `question-6`): unlike above, «silent» can be too low here.
- Ollama's default context can be shorter than the prompt, and then it cuts the prompt without an error: this run had
  `OLLAMA_CONTEXT_LENGTH=16384`. The answers vary, so another run gives slightly other numbers.
