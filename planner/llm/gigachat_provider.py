"""Paid provider usable from Russia: Sber GigaChat with structured JSON output (response_format json_schema).

Notes from the official OpenAPI spec (developers.sber.ru, /docs/files/openapi/gigachat/api.yml):
- token: POST https://ngw.devices.sberbank.ru:9443/api/v2/oauth, `Authorization: Basic <authorization key>`,
  `RqUID: <uuid4>`, form `scope=GIGACHAT_API_PERS` (individuals); the token lives 30 minutes;
- chat: POST https://api.giga.chat/v1/chat/completions with `response_format: {type: json_schema, schema, strict}`;
  the JSON comes back as a string in choices[0].message.content;
- files: POST /files (multipart `file`, `purpose=general`), then `attachments: [id]` on the user message
  (one image per message, so an album of up to MAX_ATTACHMENTS files goes as that many user messages, the text
  on the last; only the first text document is used);
- finish_reason: stop | length | blacklist (topic restrictions) | error;
- context cache: requests with the same `X-Session-ID` reuse the cached prompt prefix; usage reports it as
  `precached_prompt_tokens` (part of prompt_tokens).
Sber endpoints are signed by the Russian Trusted Root CA, which is trusted here for this client only.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import ssl
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import certifi
import httpx

from planner.llm.base import LLMError, LLMRefused, LLMRequest, PoolExhausted, ProviderUnavailable, parse_json_object
from planner.llm.schema import adapt_schema, restore_nulls

log = logging.getLogger(__name__)

DEFAULT_CA = Path(__file__).with_name("certs") / "russian_trusted_root_ca.pem"
DEFAULT_BASE_URL = "https://api.giga.chat/v1"
DEFAULT_OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
EXHAUSTED_RETRY_S = 3 * 3600  # a model whose pool was empty is tried again after this long
MAX_ATTACHMENTS = 3  # files of one message (an album of photos); the rest are dropped


class _PoolExhausted(Exception):
    """402 Payment Required: this model's token pool is used up."""


class _Refused(LLMError):
    """Another 4xx: the request itself was not accepted (a header, the schema)."""


def ssl_context(ca_bundle: str | None = None) -> ssl.SSLContext:
    """Public CAs plus the Russian Trusted Root CA — scoped to this client, not the whole system."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.load_verify_locations(cafile=ca_bundle or str(DEFAULT_CA))
    return ctx


# --- provider -----------------------------------------------------------------------


class GigaChatProvider:
    name = "gigachat"
    paid = True

    def __init__(
        self,
        auth_key: str,
        *,
        scope: str = "GIGACHAT_API_PERS",
        model: str = "GigaChat-2-Max",
        task_models: dict[str, str] | None = None,
        fallback_models: tuple[str, ...] = (),
        base_url: str = DEFAULT_BASE_URL,
        oauth_url: str = DEFAULT_OAUTH_URL,
        ca_bundle: str | None = None,
        client: httpx.AsyncClient | None = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.auth_key = auth_key
        self.scope = scope
        self.model = model
        self.task_models = task_models or {}
        # Every model has its own Freemium token pool: when one runs dry (402), the next one answers.
        self.fallback_models = fallback_models
        self.exhausted: set[str] = set()
        self._exhausted_at: dict[str, float] = {}  # when each model's pool was found empty
        self.base_url = base_url.rstrip("/")
        self.oauth_url = oauth_url
        self.ca_bundle = ca_bundle
        self._client = client
        self._now = now
        self._token: str | None = None
        self._expires = 0.0
        self._lock = asyncio.Lock()
        # Freemium allows one request at a time: a second concurrent one gets 429. Queue them instead.
        self._one_stream = asyncio.Lock()
        self.retry_delay = 2.0  # one retry after a 429 (another process or a burst)
        self.sessions = True  # X-Session-ID is sent until the API refuses it once (then off until a restart)

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=90.0, verify=ssl_context(self.ca_bundle))
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def list_models(self) -> list[str]:
        data = (await self._call("GET", "/models")).json().get("data", [])
        return [m["id"] for m in data if isinstance(m, dict) and m.get("id")]

    # --- auth ---

    async def _access_token(self, force: bool = False) -> str:
        async with self._lock:
            if self._token and not force and self._expires - 60 > self._now():
                return self._token
            try:
                resp = await self.client.post(
                    self.oauth_url,
                    headers={
                        "Authorization": f"Basic {self.auth_key}",
                        "RqUID": str(uuid.uuid4()),
                        "Accept": "application/json",
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    data={"scope": self.scope},
                )
            except httpx.HTTPError as exc:
                raise ProviderUnavailable(f"gigachat oauth: {type(exc).__name__}") from exc
            if resp.status_code in (400, 401, 403):
                raise LLMError(f"gigachat oauth rejected the authorization key ({resp.status_code})")
            if resp.status_code >= 400:
                raise ProviderUnavailable(f"gigachat oauth status {resp.status_code}")
            data = resp.json()
            expires = float(data.get("expires_at") or 0)
            if expires > 1e12:  # docs show seconds, older answers used milliseconds
                expires /= 1000
            self._token = data["access_token"]
            self._expires = expires or self._now() + 25 * 60
            return self._token

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        resp = await self._call_once(method, path, **kwargs)
        if resp.status_code == 429:
            await asyncio.sleep(self.retry_delay)
            resp = await self._call_once(method, path, **kwargs)
        if resp.status_code == 429 or resp.status_code >= 500:
            raise ProviderUnavailable(f"gigachat status {resp.status_code}")
        if resp.status_code == 402:
            raise _PoolExhausted()
        if resp.status_code >= 400:
            raise _Refused(f"gigachat status {resp.status_code}")
        return resp

    async def _call_once(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        extra = kwargs.pop("headers", {})
        for attempt in (1, 2):
            token = await self._access_token(force=attempt == 2)
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", **extra}
            try:
                resp = await self.client.request(method, f"{self.base_url}{path}", headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                raise ProviderUnavailable(f"gigachat: {type(exc).__name__}") from exc
            if resp.status_code == 401 and attempt == 1:
                continue  # token expired early: refresh once
            return resp
        raise LLMError("gigachat: unauthorized after token refresh")

    # --- files (photos, PDFs) ---

    async def _upload(self, block: dict[str, Any]) -> str:
        source = block.get("source") or {}
        if source.get("type") != "base64":
            raise LLMError("gigachat: only base64 file blocks are supported")
        media_type = source.get("media_type", "application/octet-stream")
        ext = media_type.rsplit("/", 1)[-1].replace("jpeg", "jpg")
        resp = await self._call(
            "POST", "/files",
            files={"file": (f"upload.{ext}", base64.b64decode(source["data"]), media_type)},
            data={"purpose": "general"},
        )
        return resp.json()["id"]

    async def _delete_file(self, file_id: str) -> None:
        try:
            await self._call("POST", f"/files/{file_id}/delete")
        except Exception:  # noqa: BLE001 - a 402 (_PoolExhausted) too: never hides the answer or the other files
            log.info("gigachat: could not delete an uploaded file")

    async def _user_messages(self, content: Any, uploaded: list[str]) -> list[dict[str, Any]]:
        """The user messages; each uploaded file id goes into `uploaded` at once, so the caller deletes them all
        even when a later upload fails."""
        if isinstance(content, str):
            return [{"role": "user", "content": content}]
        if isinstance(content, dict):
            return [{"role": "user", "content": json.dumps(content, ensure_ascii=False)}]
        texts: list[str] = []
        for block in content:
            if block.get("type") == "text":
                texts.append(block["text"])
            elif block.get("type") in ("image", "document") and len(uploaded) < MAX_ATTACHMENTS:
                uploaded.append(await self._upload(block))  # an album sends up to MAX_ATTACHMENTS files at once
        message: dict[str, Any] = {"role": "user", "content": "\n\n".join(texts)}
        if uploaded:
            message["attachments"] = uploaded[-1:]
        n = len(uploaded)
        firsts = [{"role": "user", "content": f"Файл {k} из {n}", "attachments": [fid]}
                  for k, fid in enumerate(uploaded[:-1], 1)]
        return [*firsts, message]

    # --- completion ---

    async def complete(self, req: LLMRequest) -> dict[str, Any]:
        async with self._one_stream:
            return await self._complete(req)

    def _forgive_exhausted(self) -> None:
        """A model found empty is tried again after EXHAUSTED_RETRY_S: the pool may have been topped up."""
        now = self._now()
        for model in list(self.exhausted):
            since = self._exhausted_at.setdefault(model, now)
            if now - since >= EXHAUSTED_RETRY_S:
                self.exhausted.discard(model)
                del self._exhausted_at[model]
        for model in [m for m in self._exhausted_at if m not in self.exhausted]:
            del self._exhausted_at[model]

    def _models(self, req: LLMRequest) -> list[str]:
        self._forgive_exhausted()
        first = req.model or self.task_models.get(req.task) or self.model
        chain = [first, *(m for m in self.fallback_models if m != first)]
        return [m for m in chain if m not in self.exhausted] or [first]

    async def _complete(self, req: LLMRequest) -> dict[str, Any]:
        schema, nullable = adapt_schema(req.schema)
        uploaded: list[str] = []
        headers = {"X-Session-ID": req.session} if req.session and self.sessions else {}
        try:
            users = await self._user_messages(req.content, uploaded)
            body = {
                "messages": [{"role": "system", "content": req.system}, *users],
                "response_format": {"type": "json_schema", "schema": schema, "strict": True},
                "max_tokens": min(req.max_tokens, 8000),
                "temperature": 0.1,
            }
            for model in self._models(req):
                try:
                    try:
                        resp = await self._call("POST", "/chat/completions", json={"model": model, **body},
                                                headers=headers)
                    except _Refused as exc:
                        if not headers:
                            raise
                        # Off only when the call without the header goes through: else the request was the cause
                        resp = await self._call("POST", "/chat/completions", json={"model": model, **body})
                        log.warning("gigachat refused X-Session-ID (%s): the cache is off until a restart", exc)
                        self.sessions, headers = False, {}
                    break
                except _PoolExhausted:
                    log.warning("gigachat: %s token pool is empty, trying the next model", model)
                    self.exhausted.add(model)
                    self._exhausted_at[model] = self._now()
            else:
                raise PoolExhausted("gigachat status 402: every token pool is empty")
        finally:
            for file_id in uploaded:
                await self._delete_file(file_id)
        try:
            payload = resp.json()
            choice = payload["choices"][0]
        except (KeyError, IndexError, ValueError) as exc:
            raise LLMError(f"{req.task}: unexpected gigachat response") from exc
        used = payload.get("usage") if isinstance(payload, dict) else None
        if isinstance(used, dict):  # counted even when the answer below turns out unusable: the tokens are spent
            req.usage = {"model": payload.get("model") or model, "prompt": used.get("prompt_tokens") or 0,
                         "completion": used.get("completion_tokens") or 0,
                         "precached": used.get("precached_prompt_tokens") or 0}
        finish = choice.get("finish_reason")
        if finish == "blacklist":
            raise LLMRefused(req.task)
        if finish == "length":
            raise LLMError(f"{req.task}: output truncated")
        text = (choice.get("message") or {}).get("content") or ""
        data = parse_json_object(text, req.schema, LLMError, f"{req.task}: gigachat")
        return restore_nulls(data, nullable)
