
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from planner.clock import Clock
from planner.llm.guard import assert_aggregate_only
from planner.repo.misc import UsageRepo
from planner.text.redact import redact

log = logging.getLogger(__name__)

DataClass = Literal["text", "aggregate"]


class LLMError(Exception):
    pass


class ProviderUnavailable(LLMError):
    """Rate limit, server error, network failure or unusable output: try the next provider."""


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


class Provider(Protocol):
    name: str
    paid: bool

    async def complete(self, req: LLMRequest) -> dict[str, Any]: ...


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


class LLM:
    def __init__(
        self,
        *,
        providers: dict[str, Provider],
        chain: list[str],
        usage: UsageRepo,
        clock: Clock,
        paid_daily_limit: int,
        task_models: dict[str, str] | None = None,
        audit_path: Path | None = None,
    ) -> None:
        self.providers = providers
        self.chain = chain
        self.usage = usage
        self.clock = clock
        self.paid_daily_limit = paid_daily_limit
        self.task_models = task_models or {}
        self.audit_path = audit_path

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
    ) -> dict[str, Any]:
        req = LLMRequest(task, system, content, schema, max_tokens, effort, model or self.task_models.get(task))
        if data_class == "text":
            req.content = redact_content(content)
            return await self._paid(req)
        if data_class != "aggregate":
            raise ValueError(f"unknown data_class {data_class!r}")

        assert_aggregate_only(content)
        req.content = json.dumps(content, ensure_ascii=False, sort_keys=True)
        failed: list[str] = []
        for name in self.chain:
            provider = self.providers.get(name)
            if provider is None:
                continue
            if provider.paid:
                return await self._paid(req, provider)
            self._audit(name, task, content)
            try:
                result = await provider.complete(req)
            except ProviderUnavailable as exc:
                log.warning("free provider %s failed for %s: %s", name, task, type(exc).__name__)
                failed.append(name)
                continue
            await self.usage.incr(self.clock.today(), name)
            return result
        raise ProviderUnavailable(f"all providers failed: {failed}")

    async def _paid(self, req: LLMRequest, provider: Provider | None = None) -> dict[str, Any]:
        provider = provider or next((p for p in self.providers.values() if p.paid), None)
        if provider is None:
            raise LLMError("paid provider is not configured")
        if await self.budget_exhausted():
            raise BudgetExceeded(f"{self.paid_daily_limit} paid calls used today")
        await self.usage.incr(self.clock.today(), provider.name)
        return await provider.complete(req)

    def _audit(self, provider: str, task: str, payload: Any) -> None:
        if self.audit_path is None:
            return
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        record = {"ts": self.clock.now().isoformat(), "provider": provider, "task": task, "payload": payload}
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
