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
from copy import deepcopy
from pathlib import Path
from typing import Any

import certifi
import httpx

from planner.llm.base import LLMError, LLMRefused, LLMRequest, PoolExhausted, ProviderUnavailable, parse_json_object

log = logging.getLogger(__name__)

DEFAULT_CA = Path(__file__).with_name("certs") / "russian_trusted_root_ca.pem"
DEFAULT_BASE_URL = "https://api.giga.chat/v1"
DEFAULT_OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
MAX_ATTACHMENTS = 3  # files of one message (an album of photos); the rest are dropped
_EMPTY_HINT = {
    "string": "Пустая строка, если значения нет.",
    "integer": "0, если значения нет.",
    "number": "0, если значения нет.",
    "object": "Объект с пустыми строками, если значения нет.",
}

Path_ = tuple[str, ...]


class _PoolExhausted(Exception):
    """402 Payment Required: this model's token pool is used up."""


class _Refused(LLMError):
    """Another 4xx: the request itself was not accepted (a header, the schema)."""


def ssl_context(ca_bundle: str | None = None) -> ssl.SSLContext:
    """Public CAs plus the Russian Trusted Root CA — scoped to this client, not the whole system."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.load_verify_locations(cafile=ca_bundle or str(DEFAULT_CA))
    return ctx




def _allow_empty(node: dict[str, Any]) -> None:
    if node.get("type") == "string" and "enum" in node and "" not in node["enum"]:
        node["enum"] = [*node["enum"], ""]
    for sub in (node.get("properties") or {}).values():
        if isinstance(sub, dict):
            _allow_empty(sub)


def adapt_schema(schema: dict[str, Any]) -> tuple[dict[str, Any], list[Path_]]:
    nullable: list[Path_] = []

    def conv(node: Any, path: Path_) -> Any:
        if not isinstance(node, dict):
            return node
        if "anyOf" in node:
            options = [o for o in node["anyOf"] if isinstance(o, dict)]
            non_null = [o for o in options if o.get("type") != "null"]
            base = conv(deepcopy(non_null[0] if non_null else options[0]), path)
            if len(non_null) < len(options):
                kind = base.get("type", "string")
                parts = (node.get("description"), base.get("description"), _EMPTY_HINT.get(kind))
                desc = " ".join(x for x in parts if x)
                base["description"] = desc
                _allow_empty(base)
                nullable.append(path)
            return base
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                out[key] = {name: conv(sub, (*path, name)) for name, sub in value.items()}
            elif key == "items":
                out[key] = conv(value, (*path, "*"))
            else:
                out[key] = deepcopy(value)
        return out

    return conv(deepcopy(schema), ()), nullable


def _is_empty(value: Any) -> bool:
    if value is None or value == "" or (isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0):
        return True
    if isinstance(value, dict):
        return all(_is_empty(v) for v in value.values())
    return False


def restore_nulls(data: Any, paths: list[Path_]) -> Any:
    def walk(node: Any, path: Path_) -> None:
        if not path or node is None:
            return
        head, rest = path[0], path[1:]
        if head == "*":
            if isinstance(node, list):
                for item in node:
                    walk(item, rest)
            return
        if not isinstance(node, dict) or head not in node:
            return
        if rest:
            walk(node[head], rest)
        elif _is_empty(node[head]):
            node[head] = None

    for p in sorted(paths, key=len, reverse=True):  # inner fields first, then their parents
        walk(data, p)
    return data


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
        except LLMError:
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

    def _models(self, req: LLMRequest) -> list[str]:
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
