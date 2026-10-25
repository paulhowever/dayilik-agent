
from __future__ import annotations

import json
from typing import Any

import anthropic

from planner.llm.base import LLMError, LLMRefused, LLMRequest, ProviderUnavailable


class AnthropicProvider:
    name = "anthropic"
    paid = True

    def __init__(
        self,
        default_model: str,
        client: anthropic.AsyncAnthropic | None = None,
        *,
        api_key: str | None = None,
        task_models: dict[str, str] | None = None,
    ) -> None:
        self.default_model = default_model
        self.task_models = task_models or {}
        self.api_key = api_key
        self._client = client

    @property
    def client(self) -> anthropic.AsyncAnthropic:
        if self._client is None:
            self._client = anthropic.AsyncAnthropic(api_key=self.api_key, timeout=60.0, max_retries=2)
        return self._client

    async def complete(self, req: LLMRequest) -> dict[str, Any]:
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": req.schema}}
        if req.effort:
            output_config["effort"] = req.effort
        try:
            response = await self.client.messages.create(
                model=req.model or self.task_models.get(req.task) or self.default_model,
                max_tokens=req.max_tokens,
                system=[{"type": "text", "text": req.system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": req.content}],
                output_config=output_config,
            )
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError) as exc:
            raise ProviderUnavailable(type(exc).__name__) from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code >= 500:
                raise ProviderUnavailable(f"status {exc.status_code}") from exc
            raise LLMError(f"anthropic status {exc.status_code}") from exc

        if response.stop_reason == "refusal":
            raise LLMRefused(req.task)
        if response.stop_reason == "max_tokens":
            raise LLMError(f"{req.task}: output truncated at max_tokens")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise LLMError(f"{req.task}: no text block in response")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMError(f"{req.task}: invalid JSON") from exc
