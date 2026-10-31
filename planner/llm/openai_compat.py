
from __future__ import annotations

import json
import re
from typing import Any

import httpx

from planner.config import Settings
from planner.llm.base import LLMRequest, ProviderUnavailable

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class OpenAICompatProvider:
    paid = False

    def __init__(
        self, name: str, base_url: str, api_key: str, model: str, client: httpx.AsyncClient | None = None
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self._client = client

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=60.0)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def complete(self, req: LLMRequest) -> dict[str, Any]:
        system = (
            f"{req.system}…"
            f"{json.dumps(req.schema, ensure_ascii=False)}"
        )
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": req.content}],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
            "max_tokens": min(req.max_tokens, 4000),
        }
        try:
            resp = await self.client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=body,
            )
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(f"{self.name}: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise ProviderUnavailable(f"{self.name}: status {resp.status_code}")
        try:
            text = resp.json()["choices"][0]["message"]["content"] or ""
            data = json.loads(_FENCE_RE.sub("", text.strip()))
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderUnavailable(f"{self.name}: unusable output") from exc
        missing = [k for k in req.schema.get("required", []) if k not in data]
        if not isinstance(data, dict) or missing:
            raise ProviderUnavailable(f"{self.name}: output misses {missing}")
        return data


def free_providers(settings: Settings, client: httpx.AsyncClient | None = None) -> dict[str, OpenAICompatProvider]:
    providers: dict[str, OpenAICompatProvider] = {}
    if settings.groq_api_key:
        providers["groq"] = OpenAICompatProvider(
            "groq", "https://api.groq.com/openai/v1", settings.groq_api_key, settings.groq_model, client
        )
    if settings.openrouter_api_key:
        providers["openrouter"] = OpenAICompatProvider(
            "openrouter", "https://openrouter.ai/api/v1", settings.openrouter_api_key, settings.openrouter_model, client
        )
    if settings.gemini_api_key:
        providers["gemini"] = OpenAICompatProvider(
            "gemini", "https://generativelanguage.googleapis.com/v1beta/openai", settings.gemini_api_key,
            settings.gemini_model, client,
        )
    if settings.cloudflare_account_id and settings.cloudflare_api_token:
        providers["cloudflare"] = OpenAICompatProvider(
            "cloudflare",
            f"https://api.cloudflare.com/client/v4/accounts/{settings.cloudflare_account_id}/ai/v1",
            settings.cloudflare_api_token, settings.cloudflare_model, client,
        )
    return providers
