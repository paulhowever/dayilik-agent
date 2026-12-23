# A server of your own

The bot is one Python process with its data in a folder. It needs a Telegram bot token and, to understand free text, a
language model: a hosted one by key, or a local one.

## Try it first

```bash
uv run dayilik chat
```

No key and no Telegram: recorded answers for five messages, a temporary database. `uv run dayilik chat --live` talks to
the model of your `.env` instead.

## The smallest setup: a private chat

1. Create a bot with @BotFather and copy its token.
2. `cp .env.example .env` and set `BOT_TOKEN`.
3. Choose a model in `.env`:
   - `LLM_ORDER=anthropic` and `ANTHROPIC_API_KEY`, or
   - `LLM_ORDER=gigachat` and `GIGACHAT_AUTH_KEY`, or
   - `LLM_ORDER=openai` with `OPENAI_BASE_URL` and `OPENAI_MODEL` for a server with OpenAI's chat completions.

   `LLM_ORDER` can name several, tried in order. With none, the bot still runs: a message is kept as a plain item
   with its text as the title.
4. Start it: `uv run python -m planner`.
5. Send `/whoami` to the bot, put your user id into `OWNER_ID` and start it again. Until then `/whoami` is the only
   thing the bot answers.

Leave `PLANNER_CHAT_ID` empty: the private chat with the bot is then the whole planner. A group with topics, one
topic a part of life, is the other mode; the comments in `.env.example` describe it.

`uv run python -m scripts.check_setup` reads `.env` and checks the token, the model and the calendar, without printing
a secret. It makes one small paid request when an Anthropic key is set, and it does not know the `openai` provider
yet: with only that one set it reports the model as missing.

## Docker

```bash
docker compose up -d --build planner
```

- Name the service. A plain `docker compose up` also starts `tunnel`, which opens a public address for the Mini App.
- The data is the folder `./data`, mounted into the container. Keep it and `.env`; the rest can be rebuilt.
- The compose file sends logs to journald and sets the time zone to `Europe/Moscow`. On a system with no journald,
  change the logging driver.

## A local model

```bash
ollama pull qwen2.5:3b
OLLAMA_CONTEXT_LENGTH=16384 ollama serve
LLM_ORDER=openai OPENAI_BASE_URL=http://localhost:11434/v1 OPENAI_MODEL=qwen2.5:3b uv run dayilik chat --live
```

- **The context length matters.** The prompt has two weeks of the plan in it. Ollama's default cuts it without an
  error, the instructions first.
- **Plain HTTP** is accepted for a local or private address only.
- **A 3B model shows that the wiring works** and is too small to plan with: in the one run kept in the repository it
  left 30 of 77 tasks silently wrong with the guards on. Take the largest model the machine runs, and try it with
  `uv run dayilik eval --live --minutes 10` before trusting it with a plan.
- `OPENAI_TIMEOUT` is 60 seconds a request; a slow machine may need more.

## What leaves the machine

With a hosted model: the message, two weeks of the plan and the remembered facts, on every call. With a local model:
nothing. Voice is transcribed on the machine. Telegram sees every message in any case. The
[threat model](threat-model.md) has the details.

## Optional parts

| part | settings | note |
|---|---|---|
| iCloud calendar | `CALDAV_URL`, `ICLOUD_USERNAME`, `ICLOUD_APP_PASSWORD` | an app-specific password, not the account's |
| Mini App | `WEBAPP_PORT`, `WEBAPP_URL` | off while the port is 0; needs a public HTTPS address |
| Voice messages | `uv sync --extra voice`, or `VOICE=1` for Docker | faster-whisper, about 0.6 GB of memory more |
| Off-site backup | `RESTIC_REPOSITORY`, `RESTIC_PASSWORD` | keep the password somewhere else too |

`.env.example` also lists settings of integrations with the author's own accounts. Their code is not in this
repository, and the settings do nothing.

## Scripts for a server

`deploy/` has the scripts the author's server runs. They assume one Linux host, Docker, and root's cron; each begins
with a comment that says when to run it.

| script | what it does | as it is? |
|---|---|---|
| `localbackup.sh` | a daily consistent copy of every database, checked, kept 14 days; a guest's copy sealed with that person's key | yes |
| `offsite_backup.sh` | the newest set into an encrypted restic repository | yes, with restic installed |
| `watchdog.sh` | one message when the bot stops answering Telegram, the disk fills or a backup is old | yes |
| `rollback.sh` | run an older image and pause the updates | with `autoupdate.sh` |
| `autoupdate.sh` | deploy the newest commit with a green CI, inside one night window | read it first |
| `peek.sh` | look into a guest's database with a stated reason, logged for the guest | yes |

`autoupdate.sh` is written around the author's routine: a window in Moscow time, a line for the user in each commit
message, and a check that can build a test image from files this repository does not have. To update by hand instead:

```bash
git pull && docker compose up -d --build planner
```

Migrations run at start. A backup before an update is `deploy/localbackup.sh`.

## Limits to know

- **Russian, and Moscow time.** The texts and the prompts are Russian, and the prompts name `Europe/Moscow`.
- **One process, SQLite.** It serves a household, not a thousand people.
- **Other people** get in only by a request you approve, each with their own database file. You can read their data
  on your server, and the consent text they accept says so. That text also names the model's provider and what it
  keeps: read it in `planner/services/access` and make it true for your setup before you let anyone in.
- **Ceilings:** `PAID_DAILY_LIMIT` caps the model calls of a day.
