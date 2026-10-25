
from __future__ import annotations

import asyncio
import io
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from planner.context import AppContext

EXTRAS_KEY = "media"


class Transcriber(Protocol):
    async def transcribe(self, data: bytes, *, kind: str) -> str: ...


class TranscriberUnavailable(RuntimeError):
    """faster-whisper is not installed (uv sync --extra voice)."""


class WhisperTranscriber:

    def __init__(self, model_name: str, compute_type: str) -> None:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise TranscriberUnavailable("faster-whisper is not installed") from exc
        self.model = WhisperModel(model_name, device="cpu", compute_type=compute_type)

    def _run(self, data: bytes) -> str:
        segments, _info = self.model.transcribe(io.BytesIO(data), language="ru", vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()

    async def transcribe(self, data: bytes, *, kind: str) -> str:
        return await asyncio.to_thread(self._run, data)


def media_state(ctx: AppContext) -> dict[str, Any]:
    return ctx.extras.setdefault(EXTRAS_KEY, {})


async def get_transcriber(ctx: AppContext, override: Transcriber | None = None) -> Transcriber:
    """The injected transcriber, or the whisper model loaded on first use and cached in ctx.extras."""
    if override is not None:
        return override
    state = media_state(ctx)
    lock = state.setdefault("whisper_lock", asyncio.Lock())
    async with lock:
        if "transcriber" not in state:
            settings = ctx.settings
            state["transcriber"] = await asyncio.to_thread(
                WhisperTranscriber, settings.whisper_model, settings.whisper_compute_type
            )
    return state["transcriber"]
