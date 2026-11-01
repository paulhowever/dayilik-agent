
from __future__ import annotations

import logging
from pathlib import Path

from planner.clock import Clock
from planner.config import Settings
from planner.llm.gigachat_provider import GigaChatProvider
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
from planner.repo.small import UsageRepo

log = logging.getLogger(__name__)


def build_llm(settings: Settings, usage: UsageRepo, clock: Clock) -> LLM:
    paid: dict[str, Provider] = {}
    if settings.gigachat_auth_key:
        paid["gigachat"] = GigaChatProvider(
            settings.gigachat_auth_key,
            scope=settings.gigachat_scope,
            model=settings.gigachat_model,
            task_models={"weekly_review": settings.gigachat_review_model},
            fallback_models=tuple(m.strip() for m in settings.gigachat_fallback_models.split(",") if m.strip()),
            base_url=settings.gigachat_base_url,
            ca_bundle=settings.gigachat_ca_bundle,
        )
    if settings.anthropic_api_key:
        from planner.llm.anthropic_provider import AnthropicProvider  # the SDK is ~35 MB RSS: import only if used

        paid["anthropic"] = AnthropicProvider(
            settings.parse_model, api_key=settings.anthropic_api_key,
            task_models={"weekly_review": settings.review_model},
        )
    if not paid:
        log.warning("no paid LLM configured: messages become plain cards without parsing")
    order = [settings.paid_provider] + [name for name in paid if name != settings.paid_provider]
    providers: dict[str, Provider] = {**free_providers(settings), **paid}
    chain = [name.strip() for name in settings.free_chain.split(",") if name.strip()]
    return LLM(
        providers=providers,
        chain=chain,
        usage=usage,
        clock=clock,
        paid_daily_limit=settings.paid_daily_limit,
        audit_path=Path(settings.data_dir) / "free_llm_requests.jsonl",
        paid_order=[name for name in order if name in paid],
    )


__all__ = [
    "LLM",
    "AggregateViolation",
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
    "GigaChatProvider",
]
