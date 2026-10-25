
from __future__ import annotations

from pathlib import Path

from planner.clock import Clock
from planner.config import Settings
from planner.llm.anthropic_provider import AnthropicProvider
from planner.llm.base import (
    LLM,
    BudgetExceeded,
    DataClass,
    LLMError,
    LLMRefused,
    LLMRequest,
    Provider,
    ProviderUnavailable,
)
from planner.llm.guard import AggregateViolation, assert_aggregate_only, collect_numbers
from planner.llm.openai_compat import OpenAICompatProvider, free_providers
from planner.repo.misc import UsageRepo


def build_llm(settings: Settings, usage: UsageRepo, clock: Clock) -> LLM:
    providers: dict[str, Provider] = dict(free_providers(settings))
    providers["anthropic"] = AnthropicProvider(settings.parse_model)
    chain = [name.strip() for name in settings.free_chain.split(",") if name.strip()]
    return LLM(
        providers=providers,
        chain=chain,
        usage=usage,
        clock=clock,
        paid_daily_limit=settings.paid_daily_limit,
        task_models={"weekly_review": settings.review_model},
        audit_path=Path(settings.data_dir) / "free_llm_requests.jsonl",
    )


__all__ = [
    "LLM",
    "AggregateViolation",
    "AnthropicProvider",
    "BudgetExceeded",
    "DataClass",
    "LLMError",
    "LLMRefused",
    "LLMRequest",
    "OpenAICompatProvider",
    "Provider",
    "ProviderUnavailable",
    "assert_aggregate_only",
    "build_llm",
    "collect_numbers",
    "free_providers",
]
