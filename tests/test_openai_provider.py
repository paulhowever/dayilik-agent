"""The provider for OpenAI-compatible chat servers (Ollama first) against a fake HTTP transport: no network."""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from planner.config import Settings, safe_base_url
from planner.llm import (
    LLM,
    AggregateViolation,
    BudgetExceeded,
    LLMError,
    LLMRefused,
    LLMRequest,
    ProviderUnavailable,
    build_llm,
)
from planner.llm.base import Unsupported
from planner.llm.openai_provider import OpenAIProvider
from planner.repo import UsageRepo
from planner.services.assistant import _BROKEN_OUTPUT_RE

URL = "http://localhost:11434/v1"
SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "items": {"type": "array", "items": {"type": "object", "properties": {
            "title": {"type": "string"},
            "date": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "kind": {"$ref": "#/$defs/kind"},
            "n": {"type": ["integer", "null"]},
        }, "required": ["title", "date", "kind", "n"]}},
    },
    "required": ["ok", "items"],
    "$defs": {"kind": {"type": "string", "enum": ["task", "event"]}},
}
GOOD = {"ok": True, "items": [{"title": "отчёт", "date": None, "kind": "task", "n": 2}]}
PNG = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "aGk="}}


def answer(content=None, *, finish="stop", usage=(100, 20, 0), refusal=None, model="qwen2.5:3b"):
    message = {"role": "assistant", "content": json.dumps(GOOD) if content is None else content}
    if refusal is not None:
        message["refusal"] = refusal
    prompt, completion, cached = usage
    return httpx.Response(200, json={
        "model": model, "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                  "prompt_tokens_details": {"cached_tokens": cached}}})


def rejected(message="response_format is not supported", param=None, status=400):
    return httpx.Response(status, json={"error": {"message": message, "type": "invalid_request_error",
                                                  "param": param, "code": None}})


class Server:
    """Answers in turn; the last answer repeats. Keeps every request it got."""

    def __init__(self, *replies) -> None:
        self.replies = list(replies) or [answer()]
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]


def provider(server: Server, **kw) -> OpenAIProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return OpenAIProvider(**{"base_url": URL, "model": "qwen2.5:3b", "client": client, **kw})


def request(**kw) -> LLMRequest:
    return LLMRequest(**{"task": "parse", "system": "sys", "content": "привет", "schema": SCHEMA, **kw})


def mode(body: dict) -> str:
    return (body.get("response_format") or {}).get("type", "prompt")


# --- the request -----------------------------------------------------------------------------------------------------

async def test_asks_for_the_schema_and_returns_the_object():
    server = Server()
    assert await provider(server).complete(request()) == GOOD
    sent, body = server.requests[0], server.bodies[0]
    assert str(sent.url) == URL + "/chat/completions" and "authorization" not in sent.headers
    assert body["model"] == "qwen2.5:3b" and body["max_tokens"] == 8000 and body["temperature"] == 0.1
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["name"] == "parse"
    closed = fmt["json_schema"]["schema"]
    assert closed["additionalProperties"] is False
    assert closed["properties"]["items"]["items"]["additionalProperties"] is False
    system, user = body["messages"]
    assert system["role"] == "system" and system["content"].startswith("sys") and "JSON" in system["content"]
    assert '"required":["ok","items"]' in system["content"]  # a server may not show the model the schema itself
    assert user == {"role": "user", "content": "привет"}


async def test_a_key_is_sent_as_a_bearer_token_and_the_callers_model_name_is_ignored():
    server = Server()
    await provider(server, api_key="test-key").complete(request(model="claude-haiku-5-5"))
    assert server.requests[0].headers["authorization"] == "Bearer test-key"
    assert server.bodies[0]["model"] == "qwen2.5:3b"


async def test_counts_tokens_before_the_answer_is_judged():
    req = request()
    with pytest.raises(LLMError, match="truncated"):
        await provider(Server(answer(finish="length", usage=(1000, 7, 900)))).complete(req)
    assert req.usage == {"model": "qwen2.5:3b", "prompt": 1000, "completion": 7, "precached": 900}


# --- structured output: json_schema, then JSON mode, then the prompt alone -------------------------------------------

async def test_falls_back_to_json_mode_and_remembers_it_for_the_task():
    server = Server(rejected(), answer(), answer())
    p = provider(server)
    assert await p.complete(request()) == GOOD
    assert await p.complete(request()) == GOOD
    assert [mode(b) for b in server.bodies] == ["json_schema", "json_object", "json_object"]
    assert '"required"' in server.bodies[1]["messages"][0]["content"]


async def test_falls_back_to_the_schema_in_the_prompt_alone():
    server = Server(rejected(), rejected(status=422), answer("```json\n" + json.dumps(GOOD) + "\n```"))
    assert await provider(server).complete(request()) == GOOD
    assert [mode(b) for b in server.bodies] == ["json_schema", "json_object", "prompt"]


async def test_a_request_the_server_rejects_in_every_mode_is_an_error_and_nothing_is_remembered():
    server = Server(rejected(), rejected(), rejected(), answer())
    p = provider(server)
    with pytest.raises(LLMError, match="400") as caught:
        await p.complete(request())
    assert not isinstance(caught.value, ProviderUnavailable)
    await p.complete(request())
    assert mode(server.bodies[3]) == "json_schema"


async def test_a_parameter_the_server_refuses_is_dropped_or_renamed_and_the_mode_stays():
    server = Server(rejected("Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens'.", "max_tokens"),
                    rejected("Unsupported value: 'temperature'", "temperature"), answer(), answer())
    p = provider(server)
    await p.complete(request())
    await p.complete(request())
    last = server.bodies[-1]
    assert [mode(b) for b in server.bodies] == ["json_schema"] * 4
    assert last["max_completion_tokens"] == 8000 and "max_tokens" not in last and "temperature" not in last


# --- failures: the same errors as with the other providers -----------------------------------------------------------

@pytest.mark.parametrize("reply", [
    httpx.ReadTimeout("slow"), httpx.ConnectError("refused"), httpx.Response(429), httpx.Response(408),
    httpx.Response(500), httpx.Response(503, text="overloaded"), httpx.Response(401), httpx.Response(403),
    httpx.Response(402),
])
async def test_an_outage_is_provider_unavailable(reply):
    server = Server(reply)
    with pytest.raises(ProviderUnavailable):
        await provider(server).complete(request())
    assert len(server.requests) == 1


@pytest.mark.parametrize("reply", [
    httpx.Response(404, json={"error": {"message": "model not found"}}),
    httpx.Response(302, headers={"location": "http://example.com/v1/chat/completions"}),
])
async def test_a_request_the_server_cannot_take_is_an_error_without_a_second_try(reply):
    server = Server(reply)
    with pytest.raises(LLMError) as caught:
        await provider(server).complete(request())
    assert not isinstance(caught.value, ProviderUnavailable) and len(server.requests) == 1


@pytest.mark.parametrize("reply", [answer(refusal="I can't help with that", content=""),
                                   answer(finish="content_filter", content="")])
async def test_a_refusal(reply):
    with pytest.raises(LLMRefused):
        await provider(Server(reply)).complete(request())


def _with(**item):
    return {"ok": True, "items": [{**GOOD["items"][0], **item}]}


@pytest.mark.parametrize("reply", [
    answer("не JSON"), answer(""), answer("[1]"), answer('{"ok": true}'), answer('{"ok": "да", "items": []}'),
    answer(json.dumps(_with(kind="meeting"))), answer(json.dumps(_with(n=True))), answer(json.dumps(_with(date=5))),
    answer(json.dumps({"ok": True, "items": [{"title": "x"}]})), answer(json.dumps({"ok": True, "items": {}})),
    httpx.Response(200, json={"choices": []}), httpx.Response(200, text="<html>"),
    httpx.Response(200, json={"choices": [{"message": {"content": None}, "finish_reason": "stop"}]}),
])
async def test_a_broken_answer_is_the_error_the_chat_retries_once(reply):
    with pytest.raises(LLMError) as caught:
        await provider(Server(reply)).complete(request())
    assert _BROKEN_OUTPUT_RE.search(str(caught.value))


async def test_the_log_names_no_word_of_a_rejected_request(caplog):
    server = Server(rejected("bad input: привет"))
    with caplog.at_level(logging.DEBUG, logger="planner"), pytest.raises(LLMError) as caught:
        await provider(server).complete(request())
    assert "привет" not in caplog.text + str(caught.value)


# --- files -----------------------------------------------------------------------------------------------------------

async def test_an_image_is_refused_before_anything_is_sent_unless_the_model_sees_pictures():
    server = Server()
    with pytest.raises(Unsupported):
        await provider(server).complete(request(content=[PNG, {"type": "text", "text": "что тут"}]))
    assert server.requests == []


async def test_images_go_as_data_urls_capped():
    server = Server()
    await provider(server, images=True).complete(request(content=[PNG] * 5 + [{"type": "text", "text": "что тут"}]))
    parts = server.bodies[0]["messages"][1]["content"]
    assert [p["type"] for p in parts] == ["image_url"] * 3 + ["text"]
    assert parts[0]["image_url"]["url"] == "data:image/png;base64,aGk="


async def test_a_pdf_is_refused_even_with_pictures_on():
    server = Server()
    pdf = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "aGk="}}
    with pytest.raises(Unsupported):
        await provider(server, images=True).complete(request(content=[pdf]))
    assert server.requests == []


async def test_text_blocks_alone_are_one_string():
    server = Server()
    content = [{"type": "text", "text": "один"}, {"type": "text", "text": "два"}]
    await provider(server).complete(request(content=content))
    assert server.bodies[0]["messages"][1]["content"] == "один\n\nдва"


# --- behind the facade -----------------------------------------------------------------------------------------------

class Backup:
    name = "backup"
    paid = True

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def complete(self, req: LLMRequest):
        if self.error:
            raise self.error
        return {"ok": "backup"}


def facade(db, clock, providers: dict, limit: int = 300) -> LLM:
    return LLM(providers=providers, usage=UsageRepo(db), clock=clock, paid_daily_limit=limit,
               paid_order=list(providers))


async def test_a_file_the_server_cannot_read_goes_to_the_next_provider(db, clock):
    llm = facade(db, clock, {"openai": provider(Server()), "backup": Backup()})
    assert await llm.complete("vision", SCHEMA, "text", system="s", content=[PNG]) == {"ok": "backup"}


async def test_a_file_nobody_can_read_is_not_an_outage(db, clock):
    llm = facade(db, clock, {"openai": provider(Server())})
    with pytest.raises(LLMError) as caught:
        await llm.complete("vision", SCHEMA, "text", system="s", content=[PNG])
    assert not isinstance(caught.value, ProviderUnavailable)


async def test_a_file_and_an_outage_behind_it_is_an_outage(db, clock):
    llm = facade(db, clock, {"openai": provider(Server()), "backup": Backup(ProviderUnavailable("down"))})
    with pytest.raises(ProviderUnavailable):
        await llm.complete("vision", SCHEMA, "text", system="s", content=[PNG])


async def test_redaction_the_guard_and_the_daily_limit_stand_in_front(db, clock):
    server = Server()
    llm = facade(db, clock, {"openai": provider(server)}, limit=1)
    with pytest.raises(AggregateViolation):
        await llm.complete("rhythm", SCHEMA, "aggregate", system="s", content={"text": "личное дело"})
    assert server.requests == []
    await llm.complete("parse", SCHEMA, "text", system="s", content="карта 4111 1111 1111 1111 до пятницы")
    assert "4111" not in server.requests[0].content.decode() and await llm.paid_calls_today() == 1
    assert await llm.usage.tokens_between(clock.today(), clock.today()) == {"qwen2.5:3b": (100, 20)}
    with pytest.raises(BudgetExceeded):
        await llm.complete("parse", SCHEMA, "text", system="s", content="ещё")
    assert len(server.requests) == 1


# --- the address -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://api.openai.com/v1", "http://localhost:11434/v1", "http://127.0.0.1:8000/v1", "http://[::1]:8000/v1",
    "http://192.168.1.20:11434/v1", "http://10.0.0.5/v1", "http://172.16.0.2/v1", "http://ollama:11434/v1",
    "http://host.docker.internal:11434/v1", "http://mac.local:11434/v1",
])
def test_an_address_the_text_may_go_to(url):
    assert safe_base_url(url)
    assert Settings(_env_file=None, openai_base_url=url).openai_base_url == url


@pytest.mark.parametrize("url", [
    "http://api.openai.com/v1", "http://8.8.8.8/v1", "http://134744072/v1", "http://0x08080808/v1",
    "http://localhost.example.com/v1", "http://localhost@example.com/v1", "http://[::ffff:8.8.8.8]/v1",
    "ftp://localhost/v1", "localhost:11434/v1", "http://", "http://[oops/v1",
])
def test_an_address_the_text_may_not_go_to(url, caplog):
    assert not safe_base_url(url)
    assert Settings(_env_file=None, openai_base_url=url).openai_base_url is None
    assert "OPENAI_BASE_URL" in caplog.text
    with pytest.raises(ValueError):
        OpenAIProvider(base_url=url, model="m")


def test_plain_http_never_goes_through_a_proxy():
    assert OpenAIProvider(base_url=URL, model="m").client.trust_env is False
    assert OpenAIProvider(base_url="https://api.openai.com/v1", model="m").client.trust_env is True


# --- the chain -------------------------------------------------------------------------------------------------------

def chain(**kw):
    return build_llm(Settings(_env_file=None, **{"openai_base_url": None, **kw}), None, None)  # type: ignore[arg-type]


def test_without_a_base_url_the_chain_is_the_one_of_today():
    llm = chain(llm_order="anthropic", anthropic_api_key="A", openai_api_key="K", openai_model="m")
    assert list(llm.providers) == ["anthropic"] and llm.paid_order == ["anthropic"]


def test_a_server_outside_llm_order_is_not_called():
    llm = chain(llm_order="anthropic", anthropic_api_key="A", openai_base_url=URL, openai_model="m")
    assert llm.paid_order == ["anthropic"]


def test_llm_order_names_the_server_openai_and_a_local_one_needs_no_key():
    llm = chain(llm_order="openai", openai_base_url=URL + "/", openai_model="qwen2.5:3b", openai_timeout=12,
                openai_images=True)
    assert llm.paid_order == ["openai"]
    made = llm.providers["openai"]
    assert isinstance(made, OpenAIProvider)
    assert (made.base_url, made.model, made.timeout, made.images, made.api_key) == (URL, "qwen2.5:3b", 12, True, None)


def test_a_server_without_a_model_name_is_skipped():
    assert chain(llm_order="openai", openai_base_url=URL).providers == {}
