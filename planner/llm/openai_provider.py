"""Any server with OpenAI's chat completions: a local model through Ollama first, vLLM, LM Studio, OpenAI itself.

The answer is asked for in the strictest way the server takes: response_format json_schema, else JSON mode, else the
schema in the prompt alone. The schema is in the system prompt in every mode, for not every server shows the model the
schema it constrains the output with, and every answer is checked against it here.

- https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create
- https://developers.openai.com/api/docs/guides/structured-outputs
- https://docs.ollama.com/api/openai-compatibility, /capabilities/structured-outputs, /context-length
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from planner.config import safe_base_url
from planner.llm.base import (
    LLMError,
    LLMRefused,
    LLMRequest,
    ProviderUnavailable,
    Unsupported,
    parse_json_object,
)
from planner.llm.gigachat_provider import MAX_ATTACHMENTS
from planner.llm.schema import closed, mismatch

log = logging.getLogger(__name__)

MODES = ("json_schema", "json_object", "prompt")
ASK_JSON = "\n\nОтветь одним объектом JSON по этой схеме, без пояснений и без markdown:\n"
REJECTED = (400, 422)  # the request itself was not taken: a mode or a parameter the server does not know
TEMPERATURE = 0.1  # extraction, not prose


def _error(resp: httpx.Response) -> dict[str, Any]:
    """The body's `error` as a dict: OpenAI sends an object, some servers a bare string or no JSON at all."""
    try:
        error = resp.json()["error"]
    except (ValueError, KeyError, TypeError):
        return {}
    return error if isinstance(error, dict) else {"message": str(error)}


def _names(resp: httpx.Response, param: str) -> bool:
    error = _error(resp)
    return error.get("param") == param or f"'{param}'" in str(error.get("message"))


class OpenAIProvider:
    name = "openai"
    paid = True  # counted and capped like the others, a local model too

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: float = 60.0,
        images: bool = False,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not safe_base_url(base_url):
            raise ValueError("an OpenAI-compatible server: https, or http to a local or private host only")
        self.base_url = base_url.rstrip("/")  # with /v1
        self.model = model  # the only one asked for: the callers' model names are other providers'
        self.api_key = api_key
        self.timeout = timeout
        self.images = images  # the model sees pictures
        self._client = client
        self._mode: dict[str, int] = {}  # per task: the first mode the server took
        self._limit = "max_tokens"  # what Ollama, vLLM and llama.cpp read; OpenAI's reasoning models want the other
        self._temperature: float | None = TEMPERATURE

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            # plain http stays in the private network: an HTTP_PROXY of the environment would carry it outside
            self._client = httpx.AsyncClient(timeout=self.timeout, trust_env=self.base_url.startswith("https:"))
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    # --- the request ---

    def _user(self, content: Any) -> Any:
        """A str as is, a dict as JSON text, blocks: text and pictures, nothing else (no common shape for a PDF)."""
        if isinstance(content, str):
            return content
        if isinstance(content, dict):
            return json.dumps(content, ensure_ascii=False)
        parts: list[dict[str, Any]] = []
        pictures = 0
        for block in content:
            kind, source = block.get("type"), block.get("source") or {}
            if kind == "text":
                parts.append({"type": "text", "text": block["text"]})
            elif kind == "image" and self.images and source.get("type") == "base64":
                pictures += 1
                if pictures <= MAX_ATTACHMENTS:
                    url = f"data:{source['media_type']};base64,{source['data']}"
                    parts.append({"type": "image_url", "image_url": {"url": url}})
            else:
                raise Unsupported(f"openai: the server takes no {kind}")
        if pictures:
            return parts
        return "\n\n".join(p["text"] for p in parts)  # a plain string: every server takes it

    def _body(self, req: LLMRequest, user: Any, mode: str) -> dict[str, Any]:
        schema = closed(req.schema)
        system = req.system + ASK_JSON + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            self._limit: req.max_tokens,
        }
        if self._temperature is not None:
            body["temperature"] = self._temperature
        if mode == "json_schema":
            body["response_format"] = {"type": mode,
                                       "json_schema": {"name": req.task, "strict": True, "schema": schema}}
        elif mode == "json_object":
            body["response_format"] = {"type": mode}
        return body

    async def _post(self, body: dict[str, Any]) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            return await self.client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
        except httpx.HTTPError as exc:  # timeouts too
            raise ProviderUnavailable(f"openai: {type(exc).__name__}") from exc

    async def _try(self, req: LLMRequest, user: Any, mode: str) -> httpx.Response:
        """One mode; a parameter this server or model refuses by name is renamed or dropped, from then on."""
        resp = await self._post(self._body(req, user, mode))
        if resp.status_code in REJECTED and self._limit == "max_tokens" and _names(resp, self._limit):
            self._limit = "max_completion_tokens"
            resp = await self._post(self._body(req, user, mode))
        if resp.status_code in REJECTED and self._temperature is not None and _names(resp, "temperature"):
            self._temperature = None
            resp = await self._post(self._body(req, user, mode))
        return resp

    async def _ask(self, req: LLMRequest, user: Any) -> httpx.Response:
        first = self._mode.get(req.task, 0)
        for n in range(first, len(MODES)):
            resp = await self._try(req, user, MODES[n])
            if resp.status_code not in REJECTED or n == len(MODES) - 1:
                break
            log.warning("openai: %s rejected as %s (%s)", req.task, MODES[n], resp.status_code)
        # remembered only once it works: else the request was the cause, not the mode
        if resp.is_success and n != first:
            self._mode[req.task] = n
        return resp

    # --- the answer ---

    def _check_status(self, req: LLMRequest, resp: httpx.Response) -> None:
        status = resp.status_code
        if resp.is_success:
            return
        # the type and code only: a server's message may quote the request
        error = _error(resp)
        why = f"openai status {status} {error.get('code') or error.get('type') or ''}".rstrip()
        if status in (401, 402, 403):
            log.error("openai: access refused (%s)", why)
            raise ProviderUnavailable(why)
        if status in (408, 429) or status >= 500:
            raise ProviderUnavailable(why)
        if status == 404:
            log.error("openai: %s: no such address or model (%s) on this server", why, self.model)
        raise LLMError(f"{req.task}: {why}")

    async def complete(self, req: LLMRequest) -> dict[str, Any]:
        resp = await self._ask(req, self._user(req.content))
        self._check_status(req, resp)
        try:
            payload = resp.json()
            choice = payload["choices"][0]
            message = choice["message"]
            finish = choice.get("finish_reason")
            refused = message.get("refusal") or finish == "content_filter"
            text = message.get("content")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMError(f"{req.task}: unexpected openai response") from exc
        used = payload.get("usage")
        if isinstance(used, dict):  # counted before the answer is judged: an unusable one spent its tokens too
            details = used.get("prompt_tokens_details") or {}
            req.usage = {"model": payload.get("model") or self.model, "prompt": used.get("prompt_tokens") or 0,
                         "completion": used.get("completion_tokens") or 0,
                         "precached": details.get("cached_tokens") or 0}
        if refused:
            raise LLMRefused(req.task)
        if finish == "length":
            raise LLMError(f"{req.task}: output truncated")
        data = parse_json_object(text if isinstance(text, str) else "", req.schema, LLMError, f"{req.task}: openai")
        wrong = mismatch(data, req.schema)
        if wrong:
            raise LLMError(f"{req.task}: openai: output misses a valid value at {wrong}")
        return data
