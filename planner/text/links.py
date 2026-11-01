
from __future__ import annotations


def internal_chat_id(chat_id: int) -> str:
    s = str(chat_id)
    return s[4:] if s.startswith("-100") else str(abs(chat_id))


def message_link(chat_id: int, msg_id: int, thread_id: int | None = None) -> str:
    base = f"https://t.me/c/{internal_chat_id(chat_id)}"
    return f"{base}/{thread_id}/{msg_id}" if thread_id else f"{base}/{msg_id}"

