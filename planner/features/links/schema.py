"""Tables of the links feature (Postgres-compatible like the core schema)."""

from __future__ import annotations

SCHEMA = """
-- hh.ru vacancies and the interview funnel (work / it topics).
CREATE TABLE IF NOT EXISTS vacancies (
    id INTEGER PRIMARY KEY,
    hh_id TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT,
    salary TEXT,
    requirements TEXT,
    status TEXT NOT NULL DEFAULT 'new'
        CHECK (status IN ('new', 'applied', 'interview', 'offer', 'rejected')),
    item_id INTEGER,
    source_chat_id INTEGER,
    source_msg_id INTEGER,
    source_thread_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Gift ideas: Yandex Market links posted in fam.
CREATE TABLE IF NOT EXISTS wishlist (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    note TEXT,
    source_chat_id INTEGER,
    source_msg_id INTEGER,
    source_thread_id INTEGER,
    created_at TEXT NOT NULL
);

-- The weekly «актуально?» of old notes in me, removed on 03.11 (the bot does not look at me): no longer written.
-- Kept so that a deployed base and a fresh one have the same shape; dropping it is a migration of its own.
CREATE TABLE IF NOT EXISTS me_reviews (
    item_id INTEGER PRIMARY KEY,
    reviewed_at TEXT NOT NULL,
    msg_id INTEGER,
    decision TEXT
);

-- General inbox: where a message was copied (ids and roles only, never text).
CREATE TABLE IF NOT EXISTS inbox_routes (
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    thread_id INTEGER,
    copy_msg_id INTEGER,
    created_at TEXT NOT NULL,
    PRIMARY KEY (chat_id, msg_id)
);
"""
