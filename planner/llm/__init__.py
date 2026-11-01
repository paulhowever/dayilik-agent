
from __future__ import annotations

import logging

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
    if not paid:
        log.warning("GIGACHAT_AUTH_KEY is not set: messages become plain cards without parsing")
    return LLM(providers=paid, usage=usage, clock=clock, paid_daily_limit=settings.paid_daily_limit)


__all__ = [
    "LLM",
    "AggregateViolation",
    "BudgetExceeded",
    "DataClass",
    "LLMError",
    "LLMRefused",
    "LLMRequest",
    "Provider",
    "ProviderUnavailable",
    "assert_aggregate_only",
    "build_llm",
    "collect_numbers",
    "GigaChatProvider",
]
