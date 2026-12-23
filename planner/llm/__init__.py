"""LLM access: one complete() interface over the configured providers (Claude, GigaChat, an OpenAI-compatible
server), in LLM_ORDER."""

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
    """The providers that have a key (openai: an address and a model), tried in LLM_ORDER."""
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
            settings.anthropic_model, api_key=settings.anthropic_api_key, base_url=settings.anthropic_base_url)
    if settings.openai_base_url and settings.openai_model:
        from planner.llm.openai_provider import OpenAIProvider

        paid["openai"] = OpenAIProvider(
            base_url=settings.openai_base_url, model=settings.openai_model, api_key=settings.openai_api_key,
            timeout=settings.openai_timeout, images=settings.openai_images)
    elif settings.openai_base_url:
        log.warning("OPENAI_BASE_URL without OPENAI_MODEL: the openai provider is skipped")
    if not paid:
        log.warning("no LLM key (ANTHROPIC_API_KEY, GIGACHAT_AUTH_KEY) or OPENAI_BASE_URL: "
                    "messages become plain cards without parsing")
    order = [name.strip() for name in settings.llm_order.split(",") if name.strip()]
    if paid and not [n for n in order if n in paid]:
        log.warning("LLM_ORDER=%s names no provider with a key: using %s", settings.llm_order, list(paid))
    return LLM(providers=paid, usage=usage, clock=clock, paid_daily_limit=settings.paid_daily_limit, paid_order=order)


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
