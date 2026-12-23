"""Single entry point for every LLM call: complete(task, schema, data_class).

data_class="text"      -> personal text, after redaction.
data_class="aggregate" -> numbers and labels only (checked by the guard), sent as JSON.
Both go through the same provider chain (LLM_ORDER), within the daily budget of calls.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from planner.clock import Clock
from planner.llm.guard import assert_aggregate_only
from planner.repo.small import UsageRepo
from planner.text.redact import redact

log = logging.getLogger(__name__)

DataClass = Literal["text", "aggregate"]


# A plain answer: the history and vault answers
ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}


class LLMError(Exception):
    pass


class ProviderUnavailable(LLMError):
    """Rate limit, server error, network failure or unusable output: try the next provider."""


class CallDeadline(ProviderUnavailable):
    """The call with its retries and fallbacks outlived CALL_DEADLINE: no second try, the caller says it is down."""


# One call with every retry and fallback (the SDK alone: 60 s x 3 tries) must end before the shutdown stops waiting
# for a handler (lifecycle.GRACE, 95 s): past it a deploy cuts the message, and Telegram never sends it again.
CALL_DEADLINE = 75.0


class PoolExhausted(ProviderUnavailable):
    """402 from every GigaChat model: no tokens left in any pool until they are topped up."""


class Unsupported(ProviderUnavailable):
    """The server lacks what the request needs (pictures, files): the next provider is tried. When none of them takes
    it, the caller gets a plain LLMError: waiting would not help."""


class LLMRefused(LLMError):
    pass


class BudgetExceeded(LLMError):
    """Daily ceiling of paid calls reached: the bot falls back to calendar-only mode."""


@dataclass
class LLMRequest:
    task: str
    system: str
    content: Any
    schema: dict[str, Any]
    max_tokens: int = 8000
    effort: str | None = "low"
    model: str | None = None
    usage: dict[str, Any] | None = None  # the provider fills {"model", "prompt", "completion", "precached"}
    session: str | None = None  # GigaChat caches the context per X-Session-ID: the same prefix is billed once


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json_object(text: str, schema: dict[str, Any], error_cls: type[LLMError], who: str) -> dict[str, Any]:
    """The model's reply as a dict with every schema-required key, else error_cls (a bare number or list included).

    The messages keep the phrases services/assistant.py:_BROKEN_OUTPUT_RE looks for."""
    try:
        data = json.loads(_FENCE_RE.sub("", text.strip()))
    except ValueError as exc:
        raise error_cls(f"{who}: invalid JSON") from exc
    if not isinstance(data, dict):
        raise error_cls(f"{who}: returned {type(data).__name__}, not an object")
    missing = [k for k in schema.get("required", []) if k not in data]
    if missing:
        raise error_cls(f"{who}: output misses {missing}")
    return data


class Provider(Protocol):
    name: str
    paid: bool

    async def complete(self, req: LLMRequest) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Call:
    """One request to a provider, for a trace in memory (services/trace): numbers and the answer's typed fields, never
    the request. answer None: it failed."""

    task: str
    provider: str
    usage: dict[str, Any]
    by: object  # the LLM asked: another person's has his own
    ms: int
    answer: dict[str, Any] | None


_OBSERVED: ContextVar[list[Call] | None] = ContextVar("llm_observed", default=None)


@contextmanager
def observed() -> Iterator[list[Call]]:
    """Inside: the calls made to providers, in order."""
    calls: list[Call] = []
    token = _OBSERVED.set(calls)
    try:
        yield calls
    finally:
        _OBSERVED.reset(token)


def redact_content(content: Any) -> Any:
    if isinstance(content, str):
        return redact(content)
    if isinstance(content, list):
        out = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                block = {**block, "text": redact(block["text"])}
            out.append(block)
        return out
    return content


# A call made on another task's behalf (a groupmate's lines through the core parse) is counted under that task, so
# its own ceiling (group_daily_tokens) sees it; the request keeps its own task and prompt.
COUNTED_AS: ContextVar[str | None] = ContextVar("llm_counted_as", default=None)


@contextmanager
def counted_as(task: str) -> Iterator[None]:
    token = COUNTED_AS.set(task)
    try:
        yield
    finally:
        COUNTED_AS.reset(token)


@dataclass
class Reserved:
    """Tokens the calls in flight are expected to spend, of all the people together (they share one)."""
    total: int = 0


# What one call is reserved for under the lock: a pessimistic size, well above a typical call, so parallel
# messages overshoot a ceiling by at most one call, as when the lock held the whole call. A fixed number, not the
# task's average: no DB read under the lock, and a new person has no history.
CALL_ESTIMATE = 20_000


@dataclass(frozen=True)
class TokenLimits:
    """A person's token ceilings: his own per day and month, and all the people's together per day
    (group_today sums them over every tenant's base). None of this applies to the owner."""

    # daily, monthly and group_daily are numbers or async readers of one (the owner's settings, read at every check)
    daily: int | Callable[[], Awaitable[int]]
    monthly: int | Callable[[], Awaitable[int]]
    group_daily: int | Callable[[], Awaitable[int]] = 0
    group_today: Callable[[], Awaitable[int]] | None = None
    # the check and the reservation of the call's tokens are one step under it (parallel messages at zero usage would
    # all pass); the model call runs outside it. The people share one (planner/tenants.py), so the ceiling of them
    # all holds too
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    reserved: Reserved = field(default_factory=Reserved)  # shared the same way
    on_tokens: Callable[[int], None] | None = None  # called with the tokens a call booked (the group's running count)
    # his usage event (kind, key): limit:tokens when a ceiling stops a call, model:refused
    on_event: Callable[[str, str], Awaitable[None]] | None = None

    async def day(self) -> int:
        return self.daily if isinstance(self.daily, int) else await self.daily()

    async def month(self) -> int:
        return self.monthly if isinstance(self.monthly, int) else await self.monthly()

    async def group_day(self) -> int:
        return self.group_daily if isinstance(self.group_daily, int) else await self.group_daily()


class LLM:
    def __init__(
        self,
        *,
        providers: dict[str, Provider],
        usage: UsageRepo,
        clock: Clock,
        paid_daily_limit: int,
        task_models: dict[str, str] | None = None,
        paid_order: list[str] | None = None,
        only_model: str | None = None,
        session_tag: str | None = None,
        limits: TokenLimits | None = None,
    ) -> None:
        self.providers = providers
        # Another person's LLM (planner/tenants.py): every task on his model whatever the code asks (never Ultra),
        # his own cache sessions, his token ceilings.
        self.only_model = only_model
        self.session_tag = session_tag
        self.limits = limits
        self._reserved = 0  # this person's calls in flight, CALL_ESTIMATE each
        self.usage = usage
        self.clock = clock
        self.paid_daily_limit = paid_daily_limit
        self.task_models = task_models or {}  # explicit per-task overrides; providers map tasks to models too
        # Paid providers in preference order: the first is primary, the rest are fallbacks.
        self.paid_order = [n for n in (paid_order or []) if n in providers] or [
            n for n, p in providers.items() if p.paid
        ]

    async def aclose(self) -> None:
        """Close the providers' HTTP clients (on shutdown)."""
        for provider in self.providers.values():
            close = getattr(provider, "aclose", None)
            if close is not None:
                await close()

    async def paid_calls_today(self) -> int:
        today = self.clock.today()
        total = 0
        for name, provider in self.providers.items():
            if provider.paid:
                total += await self.usage.get(today, name)
        return total

    async def budget_exhausted(self) -> bool:
        return await self.paid_calls_today() >= self.paid_daily_limit

    async def complete(
        self,
        task: str,
        schema: dict[str, Any],
        data_class: DataClass,
        *,
        system: str,
        content: Any,
        effort: str | None = "low",
        max_tokens: int = 8000,
        model: str | None = None,
        session: str | None = None,
    ) -> dict[str, Any]:
        req = LLMRequest(task, system, content, schema, max_tokens, effort,
                         self.only_model or model or self.task_models.get(task))
        # One session per task and day: a task's system prompt is the same in every chat, so its prefix is shared
        req.session = session or f"dayilik-{task}-{self.clock.today().isoformat()}"
        if self.session_tag:  # people's prompts never share a cached prefix
            req.session = f"{req.session}-{self.session_tag}"
        # (providers resolve their own model per task when req.model is None)
        if data_class == "text":
            req.content = redact_content(content)
            return await self._paid(req)
        if data_class != "aggregate":
            raise ValueError(f"unknown data_class {data_class!r}")

        assert_aggregate_only(content)
        req.content = json.dumps(content, ensure_ascii=False, sort_keys=True)
        return await self._paid(req)

    async def _paid(self, req: LLMRequest) -> dict[str, Any]:
        """Primary paid provider, then the fallbacks when it is unavailable (429, 5xx, network)."""
        if not self.paid_order:
            raise LLMError("paid provider is not configured")
        deadline = asyncio.get_running_loop().time() + CALL_DEADLINE  # the wait for the people's lock counts too
        if self.limits is None:
            return await self._call(req, deadline)
        try:
            async with asyncio.timeout_at(deadline):
                await self.limits.lock.acquire()
        except TimeoutError as exc:  # another person's call held it: his would only start past the deadline
            raise CallDeadline(f"{req.task}: the token limits stayed busy for {CALL_DEADLINE:.0f} s") from exc
        try:
            await self._within_limits()
            self._reserved += CALL_ESTIMATE
            self.limits.reserved.total += CALL_ESTIMATE
        finally:
            self.limits.lock.release()
        try:
            return await self._call(req, deadline)  # outside the lock: the people's calls overlap
        except LLMRefused:
            await self._event("model", "refused")
            raise
        finally:  # the actual tokens are booked by now (_count_tokens); plain sums, so no lock needed
            self._reserved -= CALL_ESTIMATE
            self.limits.reserved.total -= CALL_ESTIMATE

    async def _call(self, req: LLMRequest, deadline: float) -> dict[str, Any]:
        failed: list[tuple[str, ProviderUnavailable]] = []
        for name in self.paid_order:
            if await self.budget_exhausted():
                raise BudgetExceeded(f"{self.paid_daily_limit} paid calls used today")
            await self.usage.incr(self.clock.today(), name)
            req.usage = None
            answer, started = None, time.monotonic()
            timer = asyncio.timeout_at(deadline)
            try:
                async with timer:
                    answer = await self.providers[name].complete(req)
                    return answer
            except TimeoutError as exc:
                if timer.expired():  # the next provider would only start past the deadline
                    log.warning("paid provider %s: %s past the %.0f s deadline", name, req.task, CALL_DEADLINE)
                    raise CallDeadline(f"{req.task}: no answer in {CALL_DEADLINE:.0f} s") from exc
                log.warning("paid provider %s failed for %s: TimeoutError", name, req.task)  # its own, not ours
                failed.append((name, ProviderUnavailable("TimeoutError")))
            except ProviderUnavailable as exc:
                log.warning("paid provider %s failed for %s: %s", name, req.task, type(exc).__name__)
                failed.append((name, exc))
            finally:  # a truncated or broken answer spent its tokens too
                if (calls := _OBSERVED.get()) is not None:
                    ms = round((time.monotonic() - started) * 1000)
                    calls.append(Call(req.task, name, dict(req.usage or {}), self, ms, answer))
                await self._count_tokens(name, req)
        if all(isinstance(exc, PoolExhausted) for _, exc in failed):
            raise PoolExhausted(f"paid providers have no tokens left: {[n for n, _ in failed]}")
        if all(isinstance(exc, Unsupported) for _, exc in failed):
            raise LLMError(f"{req.task}: no provider takes this request: {[n for n, _ in failed]}")
        raise ProviderUnavailable(f"paid providers failed: {[n for n, _ in failed]}")

    async def _event(self, kind: str, key: str) -> None:
        if self.limits is not None and self.limits.on_event is not None:
            await self.limits.on_event(kind, key)

    async def _within_limits(self) -> None:
        try:
            await self._check_limits()
        except BudgetExceeded:
            await self._event("limit", "tokens")
            raise

    async def _check_limits(self) -> None:
        limits = self.limits
        if limits is None:
            return
        today = self.clock.today()
        day = sum(p + c for p, c in (await self.usage.tokens_between(today, today)).values())
        daily = await limits.day()
        if day + self._reserved >= daily:
            raise BudgetExceeded(f"{daily} tokens used today")
        month = sum(p + c for p, c in (await self.usage.tokens_between(today.replace(day=1), today)).values())
        monthly = await limits.month()
        if month + self._reserved >= monthly:
            raise BudgetExceeded(f"{monthly} tokens used this month")
        if limits.group_today is not None:
            ceiling = await limits.group_day()
            if await limits.group_today() + limits.reserved.total >= ceiling:
                raise BudgetExceeded(f"{ceiling} tokens used today by everyone but the owner")

    async def _count_tokens(self, provider: str, req: LLMRequest) -> None:
        used = req.usage
        if not used:
            return
        model = str(used.get("model") or req.model or provider)
        prompt, completion = int(used.get("prompt") or 0), int(used.get("completion") or 0)
        await self.usage.add_tokens(self.clock.today(), model, prompt, completion, task=COUNTED_AS.get() or req.task,
                                    precached=int(used.get("precached") or 0))
        if self.limits is not None and self.limits.on_tokens is not None:
            self.limits.on_tokens(prompt + completion)
