-- Core schema (SQLite). Timestamps are TEXT in ISO 8601 with offset, JSON is stored as TEXT.
-- CREATE IF NOT EXISTS never changes a table that already exists: a new column or an index on one goes into
-- planner/migrations.py (the column may be listed here too, for fresh databases; its index never).

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    uid TEXT NOT NULL UNIQUE,
    type TEXT NOT NULL CHECK (type IN ('event', 'deadline', 'task', 'note')),
    title TEXT NOT NULL,
    topic TEXT,
    subject TEXT,
    stage TEXT,
    start_at TEXT,
    end_at TEXT,
    all_day INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('proposed', 'active', 'done', 'dropped')),
    source_chat_id INTEGER,
    source_msg_id INTEGER,
    source_thread_id INTEGER,
    source_line_hash TEXT,
    calendar_uid TEXT,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS items_source ON items (source_chat_id, source_msg_id);
CREATE INDEX IF NOT EXISTS items_status_start ON items (status, start_at);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    thread_id INTEGER,
    topic TEXT,
    date TEXT NOT NULL,
    edited_date TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('text', 'voice', 'video_note', 'photo', 'doc', 'forward')),
    text_hash TEXT,
    transcript TEXT,
    text TEXT,
    source TEXT NOT NULL DEFAULT 'live' CHECK (source IN ('live', 'import')),
    UNIQUE (chat_id, msg_id)
);
CREATE INDEX IF NOT EXISTS messages_date ON messages (date);

-- Every edit timestamp (rhythm metrics need edit times, not only the last one).
CREATE TABLE IF NOT EXISTS message_edits (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    edited_date TEXT NOT NULL,
    UNIQUE (chat_id, msg_id, edited_date)
);

-- Last known segmentation of a message, the basis of line-by-line edit diffs.
CREATE TABLE IF NOT EXISTS segments (
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    line_hash TEXT NOT NULL,
    text TEXT NOT NULL,
    context TEXT,
    day TEXT,
    struck INTEGER NOT NULL DEFAULT 0,
    heading INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, msg_id, idx)
);

CREATE TABLE IF NOT EXISTS cards (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    bot_msg_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL REFERENCES items (id),
    state TEXT NOT NULL CHECK (state IN ('shown', 'accepted', 'rejected')),
    category TEXT NOT NULL,
    auto INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (chat_id, bot_msg_id)
);
CREATE INDEX IF NOT EXISTS cards_item ON cards (item_id);

CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    group_id TEXT NOT NULL,
    action TEXT NOT NULL,
    item_id INTEGER,
    before TEXT,
    after TEXT,
    actor TEXT NOT NULL CHECK (actor IN ('user', 'bot')),
    undone INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS journal_group ON journal (group_id);
CREATE INDEX IF NOT EXISTS journal_item ON journal (item_id);

CREATE TABLE IF NOT EXISTS glossary (
    short TEXT PRIMARY KEY,
    full TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS plan_events (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('day_closed', 'rolled_over', 'dropped', 'training_done', 'stage_changed')),
    item_id INTEGER,
    planned_for TEXT,
    meta TEXT NOT NULL DEFAULT '{}',
    group_id TEXT  -- the action group that wrote the fact (migration 0002), so /undo takes it back
);
CREATE INDEX IF NOT EXISTS plan_events_ts ON plan_events (ts);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- thread_id 0 = General (Telegram sends no message_thread_id there).
CREATE TABLE IF NOT EXISTS topics (
    thread_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_usage (
    day TEXT NOT NULL,
    provider TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, provider)
);

CREATE TABLE IF NOT EXISTS proactive_log (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    kind TEXT NOT NULL,
    sent INTEGER NOT NULL,
    reason TEXT
);
CREATE INDEX IF NOT EXISTS proactive_day ON proactive_log (day, sent);

-- Proactive messages that hit quiet hours wait here until the quiet window ends.
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    topic TEXT NOT NULL,
    text TEXT NOT NULL,
    kb TEXT,
    mute_topic TEXT
);

-- Bot prompts waiting for a typed reply (time, date, free-form answers).
CREATE TABLE IF NOT EXISTS pending_inputs (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    prompt_msg_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    item_id INTEGER,
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE (chat_id, prompt_msg_id)
);

CREATE TABLE IF NOT EXISTS mutes (
    topic TEXT PRIMARY KEY,
    until TEXT
);

-- Optional evening self-rating 1-5 (setting ask_mood); written by proactive, read by rhythm.
CREATE TABLE IF NOT EXISTS day_scores (
    day TEXT PRIMARY KEY,
    score INTEGER NOT NULL CHECK (score BETWEEN 1 AND 5),
    ts TEXT NOT NULL
);

-- Telegram updates already handled (update_id is the bot's own counter): a copy delivered again after a restart
-- or a failed getUpdates is dropped (bot/middleware.SeenUpdates); a day is kept (services/housekeeping).
CREATE TABLE IF NOT EXISTS seen_updates (
    update_id INTEGER PRIMARY KEY,
    at TEXT NOT NULL
);

-- User messages consumed as replies (to prompts or cards): their later edits are not planner content.
CREATE TABLE IF NOT EXISTS handled_replies (
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    PRIMARY KEY (chat_id, msg_id)
);

-- Chat with the model in the «бот» topic and the private chat: recent turns for follow-ups.
CREATE TABLE IF NOT EXISTS assistant_turns (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    thread_id INTEGER,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS assistant_turns_chat ON assistant_turns (chat_id, thread_id, id);

-- «напомни …» in the «бот» topic: one message at the asked time, with snooze buttons.
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    thread_id INTEGER,
    text TEXT NOT NULL,
    due_at TEXT NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    item_id INTEGER  -- the item a «⏰ Напомнить» press set it for; NULL for «напомни …» in words
);
CREATE INDEX IF NOT EXISTS reminders_due ON reminders (sent, due_at);


-- Actions proposed from the «бот» chat (hide classes, remember, a setting): applied only on «Да».
CREATE TABLE IF NOT EXISTS chat_actions (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    arg TEXT NOT NULL,
    created_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'done', 'cancelled'))
);

-- News from the chat with the bot recorded in the plan (or offered with «📌 В план»): the receipt message, the
-- journal group «Не то» undoes and the items the receipt names. src_*: the owner's message the lines came from.
CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    thread_id INTEGER,
    src_msg_id INTEGER NOT NULL,
    src_topic TEXT NOT NULL,
    src_date TEXT NOT NULL,
    src_kind TEXT NOT NULL DEFAULT 'text',
    bot_msg_id INTEGER,
    topic TEXT NOT NULL,
    lines TEXT NOT NULL,
    text TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('offered', 'recorded', 'undone')),
    group_id TEXT,
    item_ids TEXT NOT NULL DEFAULT '[]',
    kept_ids TEXT NOT NULL DEFAULT '[]',  -- lines that matched an open item: shown as «уже в плане», never undone
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS captures_bot_msg ON captures (chat_id, bot_msg_id);
-- The removed weekly «висят без даты»: no longer written. Kept so that a deployed base and a fresh one
-- have the same shape; dropping it is a migration of its own.
CREATE TABLE IF NOT EXISTS undated_reviews (
    item_id INTEGER PRIMARY KEY,
    reviewed_at TEXT NOT NULL,
    msg_id INTEGER,
    decision TEXT
);
-- Usage metrics (services/metrics): what was used, never what was said. kind + a short word, no texts, no ids.
CREATE TABLE IF NOT EXISTS usage_events (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS usage_events_at ON usage_events (at);
-- Who looked into this person's data: who, when, what kind and the owner's reason;
-- never a text of his. In his own base, so /forget takes it; he sees it in /memory and the Mini App's «Память».
-- told: the line «владелец открыл твою базу» went to him (a ticket he sent himself is told at once).
CREATE TABLE IF NOT EXISTS access_log (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    who TEXT NOT NULL CHECK (who IN ('owner', 'maintainer')),
    what TEXT NOT NULL CHECK (what IN ('ticket', 'base', 'backup')),
    why TEXT NOT NULL DEFAULT '',
    ticket INTEGER,
    told INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS access_log_at ON access_log (at);
