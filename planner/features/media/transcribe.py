"""Speech to text on the server: faster-whisper (optional extra `voice`). Audio never leaves the host.

The host may have a single CPU shared with other work, so the model decodes on one thread, one record at a time
(queue(ctx)), in its own worker thread with the lowest CPU priority: the event loop and the other jobs keep running.
The model (≈0.5 GB for small) is cached on the data volume, not in the container.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

EXTRAS_KEY = "media"
CPU_THREADS = 1  # leave the CPU to everything else


class Transcriber(Protocol):
    async def transcribe(self, data: bytes, *, kind: str) -> str: ...


@dataclass(frozen=True)
class Segment:
    """A piece of a long record: seconds from its start, and what was said."""

    start: float
    end: float
    text: str


@dataclass
class RecordProgress:
    """Shared between the event loop and the whisper thread: the thread writes total and done (plain floats),
    the loop reads them for the progress line and sets cancel on shutdown (checked between segments)."""

    limit: float  # seconds; a longer record raises TooLong once its real length is known
    total: float | None = None
    done: float = 0.0
    cancel: threading.Event = field(default_factory=threading.Event)


class LongTranscriber(Protocol):
    async def segments(self, data: bytes, *, kind: str, progress: RecordProgress) -> list[Segment]: ...


class TranscriberUnavailable(RuntimeError):
    """faster-whisper is not installed (uv sync --extra voice)."""


class TooLong(ValueError):
    """The decoded record is longer than RecordProgress.limit (files without a duration from Telegram)."""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"record is {seconds:.0f} s long")
        self.seconds = seconds


class Cancelled(RuntimeError):
    """RecordProgress.cancel was set: the bot is shutting down."""


def _lower_priority() -> None:
    """Executor initializer: nice 19 for the whisper thread only (on Linux a thread has its own nice value, and the
    decoder threads it starts inherit it). Elsewhere a no-op."""
    if sys.platform != "linux":
        return
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)
    except OSError as exc:
        log.warning("could not lower the whisper thread priority: %s", exc)


def whisper_executor(ctx: AppContext) -> ThreadPoolExecutor:
    """One low-priority worker thread for loading the model and decoding (never the loop's default executor:
    a niced thread there would slow down every other to_thread call)."""
    state = media_state(ctx)
    if "executor" not in state:
        state["executor"] = ThreadPoolExecutor(max_workers=1, thread_name_prefix="whisper", initializer=_lower_priority)
    return state["executor"]


class WhisperTranscriber:
    """faster-whisper on CPU. The model is loaded once; decoding runs in the whisper worker thread."""

    def __init__(self, model_name: str, compute_type: str, cache_dir: str | None = None,
                 executor: ThreadPoolExecutor | None = None) -> None:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise TranscriberUnavailable("faster-whisper is not installed") from exc
        self.executor = executor
        self.model = WhisperModel(model_name, device="cpu", compute_type=compute_type, cpu_threads=CPU_THREADS,
                                  num_workers=1, download_root=cache_dir)

    def _run(self, data: bytes) -> str:
        segments, _info = self.model.transcribe(io.BytesIO(data), language="ru", vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()

    async def transcribe(self, data: bytes, *, kind: str) -> str:
        return await asyncio.get_running_loop().run_in_executor(self.executor, self._run, data)

    def _run_segments(self, data: bytes, progress: RecordProgress) -> list[Segment]:
        pieces, info = self.model.transcribe(io.BytesIO(data), language="ru", vad_filter=True)
        progress.total = float(info.duration)
        if progress.total > progress.limit:
            raise TooLong(progress.total)
        out: list[Segment] = []
        for piece in pieces:  # lazy: each step decodes the next ~30 s window
            if progress.cancel.is_set():
                raise Cancelled("shutdown")
            text = piece.text.strip()
            if text:
                out.append(Segment(float(piece.start), float(piece.end), text))
            progress.done = float(piece.end)
        return out

    async def segments(self, data: bytes, *, kind: str, progress: RecordProgress) -> list[Segment]:
        return await asyncio.get_running_loop().run_in_executor(self.executor, self._run_segments, data, progress)


def media_state(ctx: AppContext) -> dict[str, Any]:
    """Per-process state of the feature kept on the context (model, lock, queue, one-time notices)."""
    return ctx.extras.setdefault(EXTRAS_KEY, {})


def queue(ctx: AppContext) -> asyncio.Semaphore:
    """One transcription at a time, short voice messages and long records alike: the rest wait their turn."""
    return media_state(ctx).setdefault("whisper_queue", asyncio.Semaphore(1))


def cache_dir(ctx: AppContext) -> str:
    """The model cache on the data volume (/app/data/hf in Docker): survives rebuilds, not downloaded again."""
    return str(ctx.shared_path("hf"))


async def get_transcriber(ctx: AppContext, override: Transcriber | None = None) -> Transcriber:
    """The injected transcriber, or the whisper model loaded on first use and cached in ctx.extras."""
    if override is not None:
        return override
    state = media_state(ctx)
    lock = state.setdefault("whisper_lock", asyncio.Lock())
    async with lock:
        if "transcriber" not in state:
            settings, executor = ctx.settings, whisper_executor(ctx)
            state["transcriber"] = await asyncio.get_running_loop().run_in_executor(
                executor, WhisperTranscriber, settings.whisper_model, settings.whisper_compute_type, cache_dir(ctx),
                executor,
            )
    return state["transcriber"]


def shutdown_executor(ctx: AppContext) -> None:
    executor = media_state(ctx).pop("executor", None)
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)
