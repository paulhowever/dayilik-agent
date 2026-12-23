"""Media message basics: the attached file without aiogram types, format detection, direct replies."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from planner.services.chat import chat_text
from planner.services.dispatch import dispatch_text

if TYPE_CHECKING:
    from aiogram.types import InlineKeyboardMarkup, Message

    from planner.context import AppContext
    from planner.models import IncomingMessage

MB = 1024 * 1024
TELEGRAM_LIMIT = 20 * MB  # getFile refuses bigger files
IMAGE_LIMIT = 5 * MB  # per-image limit of the vision models

PDF = "application/pdf"
XLSX_MIMES = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel.sheet.macroenabled.12",
}
RECORDING_EXTENSIONS = (".mp3", ".m4a", ".ogg", ".oga", ".opus", ".wav", ".flac", ".aac", ".mp4", ".mov", ".mkv",
                        ".webm", ".avi")
VISION_IMAGE_TYPES = {"image/jpeg", "image/png"}  # every vision provider reads these; GIF and WebP are refused

TOO_BIG = "Файл больше 20 МБ: Telegram не даёт боту его скачать. Сожми его или пришли текстом."


@dataclass(frozen=True)
class FileRef:
    """A downloadable file attached to a message. kind: voice, video_note, audio, video, photo, document or
    animation (a GIF, which Telegram sends as an mp4 document).
    duration: seconds, as Telegram reports it for voice, video notes, audio and video (None for other files).
    width, height: a photo's, as Telegram compressed it (None for other files)."""

    file_id: str
    kind: str
    size: int | None = None
    mime: str | None = None
    name: str | None = None
    duration: int | None = None
    width: int | None = None
    height: int | None = None

    @property
    def is_wide_photo(self) -> bool:
        """A photo wider than 2:1: Telegram's compression leaves its small text unreadable."""
        return self.kind == "photo" and (self.width or 0) > 2 * (self.height or 0)

    @property
    def too_big(self) -> bool:
        return (self.size or 0) > TELEGRAM_LIMIT

    @property
    def is_pdf(self) -> bool:
        return self.mime == PDF or (self.name or "").lower().endswith(".pdf")

    @property
    def is_image(self) -> bool:
        return self.kind == "photo" or (self.mime or "").startswith("image/")

    @property
    def is_recording(self) -> bool:
        """Audio or video to transcribe: a voice, a video note, an audio or video, or such a file as a document."""
        if self.kind in ("voice", "video_note", "audio", "video"):
            return True
        if self.kind != "document":
            return False  # a photo, or a GIF animation (an mp4 without sound)
        mime = self.mime or ""
        return mime.startswith(("audio/", "video/")) or (self.name or "").lower().endswith(RECORDING_EXTENSIONS)

    @property
    def is_xlsx(self) -> bool:
        return self.mime in XLSX_MIMES or (self.name or "").lower().endswith((".xlsx", ".xlsm"))


def file_of(message: Message) -> FileRef | None:
    """Pick the file of a voice, video note, audio, video, photo or document message."""
    if message.voice is not None:
        v = message.voice
        return FileRef(v.file_id, "voice", v.file_size, v.mime_type or "audio/ogg", duration=v.duration)
    if message.video_note is not None:
        vn = message.video_note
        return FileRef(vn.file_id, "video_note", vn.file_size, "video/mp4", duration=vn.duration)
    if message.audio is not None:
        a = message.audio
        return FileRef(a.file_id, "audio", a.file_size, a.mime_type, a.file_name, duration=a.duration)
    if message.video is not None:
        vd = message.video
        return FileRef(vd.file_id, "video", vd.file_size, vd.mime_type, vd.file_name, duration=vd.duration)
    if message.photo:
        # The largest size Claude accepts; Telegram photos are JPEG.
        sizes = sorted(message.photo, key=lambda p: p.width * p.height)
        fitting = [p for p in sizes if (p.file_size or 0) <= IMAGE_LIMIT]
        best = fitting[-1] if fitting else sizes[-1]
        return FileRef(best.file_id, "photo", best.file_size, "image/jpeg", width=best.width, height=best.height)
    if message.document is not None:
        d = message.document
        kind = "animation" if message.animation is not None else "document"  # a GIF comes as an mp4 document
        return FileRef(d.file_id, kind, d.file_size, d.mime_type, d.file_name)
    return None


def sniff_media_type(data: bytes) -> str | None:
    """Real type by magic bytes: Telegram mime types of documents are only what the sender's client said."""
    if data.startswith(b"%PDF"):
        return PDF
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


async def reply(ctx: AppContext, msg: IncomingMessage, text: str, kb: InlineKeyboardMarkup | None = None) -> int:
    """Answer the user's own message in its topic (not a proactive message, so no daily limit)."""
    return await ctx.tg.send(text, thread_id=msg.thread_id, kb=kb, reply_to=msg.msg_id, chat_id=msg.chat_id)


async def caption_fallback(ctx: AppContext, msg: IncomingMessage) -> None:
    """The file could not be read: its caption is still a normal message (cards, or plain cards without LLM)."""
    if msg.text.strip():
        await dispatch_text(ctx, replace(msg, reply_to_msg_id=None))


async def chat_caption(ctx: AppContext, msg: IncomingMessage) -> None:
    """The same in the chat with the bot: the caption of an unread file is news like typed text there."""
    if msg.text.strip():
        await chat_text(ctx, replace(msg, reply_to_msg_id=None))
