"""Claude through the official SDK: structured JSON output, the system prompt cached, tokens counted.

Another person's LLM (planner/tenants.py) asks for a GigaChat model name; this provider only honours names with
"claude" in them (claude-*, or anthropic/claude-* behind a gateway).
"""

from __future__ import annotations

import json
import logging
from typing import Any

import anthropic

from planner.llm.base import (
    LLMError,
    LLMRefused,
    LLMRequest,
    PoolExhausted,
    ProviderUnavailable,
    parse_json_object,
)
from planner.llm.gigachat_provider import MAX_ATTACHMENTS

log = logging.getLogger(__name__)


def _content(content: Any) -> Any:
    """A str as is, a dict as JSON text, blocks (already in the API's shape) with the files capped."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False)
    out: list[dict[str, Any]] = []
    files = 0
    for block in content:
        if block.get("type") in ("image", "document"):
            files += 1
            if files > MAX_ATTACHMENTS:
                continue
        out.append(block)
    return out


def _closed(node: Any) -> Any:
    if isinstance(node, list):
        return [_closed(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {k: _closed(v) for k, v in node.items()}
    if (out.get("type") == "object" or "properties" in out) and "additionalProperties" not in out:
        out["additionalProperties"] = False
    return out


def _api_message(exc: anthropic.APIStatusError) -> str:
    """The API's own error text (body error.message, else the SDK message), cut: never headers, so never the key."""
    error = exc.body.get("error") if isinstance(exc.body, dict) else None
    text = error.get("message") if isinstance(error, dict) else None
    return str(text or exc.message)[:300]


class AnthropicProvider:
    name = "anthropic"
    paid = True

    def __init__(
        self,
        model: str,
        client: anthropic.AsyncAnthropic | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        task_models: dict[str, str] | None = None,
    ) -> None:
        self.model = model
        self.task_models = task_models or {}
        self.api_key = api_key
        self.base_url = base_url  # a gateway (Vercel AI Gateway) instead of api.anthropic.com
        self._client = client

    @property
    def client(self) -> anthropic.AsyncAnthropic:
        if self._client is None:
            self._client = anthropic.AsyncAnthropic(
                api_key=self.api_key, base_url=self.base_url, timeout=60.0, max_retries=2)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()

    def _model(self, req: LLMRequest) -> str:
        for asked in (req.model, self.task_models.get(req.task)):
            if asked and "claude" in asked.lower():  # also a gateway name: anthropic/claude-haiku-5-5
                return asked
        return self.model

    async def complete(self, req: LLMRequest) -> dict[str, Any]:
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": _closed(req.schema)}}
        if req.effort:
            output_config["effort"] = req.effort
        response = await self._create(req, output_config)
        usage = response.usage
        read = usage.cache_read_input_tokens or 0
        # counted before the answer is judged: a truncated or refused one spent its tokens too
        req.usage = {"model": response.model, "completion": usage.output_tokens, "precached": read,
                     "prompt": usage.input_tokens + (usage.cache_creation_input_tokens or 0) + read}
        if response.stop_reason == "refusal":
            raise LLMRefused(req.task)
        if response.stop_reason == "max_tokens":
            raise LLMError(f"{req.task}: output truncated")
        text = next((b.text for b in response.content if b.type == "text"), "")
        return parse_json_object(text, req.schema, LLMError, f"{req.task}: anthropic")

    async def _create(self, req: LLMRequest, output_config: dict[str, Any]) -> Any:
        try:
            return await self.client.messages.create(
                model=self._model(req),
                max_tokens=req.max_tokens,
                # the stable system prompt first: repeated calls of a task read it from the cache
                system=[{"type": "text", "text": req.system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": _content(req.content)}],
                output_config=output_config,  # type: ignore[arg-type]  # a plain dict: the SDK types it as a TypedDict
            )
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            log.error("anthropic: access refused (%s): %s", exc.status_code, _api_message(exc))
            raise ProviderUnavailable(type(exc).__name__) from exc
        except anthropic.BadRequestError as exc:
            if "credit balance" in str(exc).lower():
                log.error("anthropic: no credits left: top up the balance in the console")
                raise PoolExhausted("anthropic: credit balance is empty") from exc
            log.warning("anthropic: %s request rejected (400): %s", req.task, _api_message(exc))
            raise LLMError(f"{req.task}: anthropic rejected the request (400)") from exc
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError) as exc:
            raise ProviderUnavailable(type(exc).__name__) from exc  # APITimeoutError is a connection error
        except anthropic.APIStatusError as exc:
            if exc.status_code >= 500:
                raise ProviderUnavailable(f"status {exc.status_code}") from exc
            raise LLMError(f"{req.task}: anthropic status {exc.status_code}") from exc
