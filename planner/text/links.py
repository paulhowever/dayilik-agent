
from __future__ import annotations


def internal_chat_id(chat_id: int) -> str:
    s = str(chat_id)
    return s[4:] if s.startswith("-100") else str(abs(chat_id))


def message_link(chat_id: int, msg_id: int, thread_id: int | None = None) -> str | None:
    """None outside a supergroup or channel (the owner's private chat): t.me/c opens nothing there."""
    if not str(chat_id).startswith("-100"):
        return None
    base = f"https://t.me/c/{internal_chat_id(chat_id)}"
    return f"{base}/{thread_id}/{msg_id}" if thread_id else f"{base}/{msg_id}"

