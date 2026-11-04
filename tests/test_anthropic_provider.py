"""AnthropicProvider against a fake SDK client (no network)."""

from types import SimpleNamespace

import anthropic
import httpx
import pytest

from planner.llm import LLMError, LLMRefused, LLMRequest, ProviderUnavailable
from planner.llm.base import PoolExhausted
from planner.llm.anthropic_provider import AnthropicProvider

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
          "additionalProperties": False}


def reply(text='{"ok": true}', stop="end_turn", inp=100, out=20, created=0, read=0, model="claude-haiku-5-5"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)], stop_reason=stop, model=model,
        usage=SimpleNamespace(input_tokens=inp, output_tokens=out, cache_creation_input_tokens=created,
                              cache_read_input_tokens=read))


class FakeMessages:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result


class FakeClient:
    def __init__(self, result=None, error=None):
        self.messages = FakeMessages(result if result is not None else reply(), error)


def request(**kw):
    return LLMRequest(**{"task": "parse", "system": "sys", "content": "привет", "schema": SCHEMA, **kw})


async def test_returns_the_json_object_and_asks_for_structured_output():
    client = FakeClient()
    provider = AnthropicProvider("claude-haiku-5-5", client)  # type: ignore[arg-type]
    assert await provider.complete(request()) == {"ok": True}
    call = client.messages.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}, "effort": "low"}
    assert call["system"] == [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}]
    assert call["messages"] == [{"role": "user", "content": "привет"}]
    assert "temperature" not in call


async def test_counts_tokens_with_the_cache_included():
    req = request()
    client = FakeClient(reply(inp=10, out=5, created=100, read=900))
    await AnthropicProvider("claude-haiku-5-5", client).complete(req)  # type: ignore[arg-type]
    assert req.usage == {"model": "claude-haiku-5-5", "prompt": 1010, "completion": 5, "precached": 900}


@pytest.mark.parametrize("asked", ["GigaChat-2-Pro", None])
async def test_a_gigachat_model_name_never_reaches_the_api(asked):
    client = FakeClient()
    await AnthropicProvider("claude-haiku-5-5", client).complete(request(model=asked))  # type: ignore[arg-type]
    assert client.messages.calls[0]["model"] == "claude-haiku-5-5"


async def test_a_claude_model_name_is_honoured():
    client = FakeClient()
    await AnthropicProvider("claude-haiku-5-5", client).complete(request(model="claude-sonnet-5-5"))  # type: ignore[arg-type]
    assert client.messages.calls[0]["model"] == "claude-sonnet-5-5"


async def test_a_dict_content_goes_as_json_text():
    client = FakeClient()
    await AnthropicProvider("claude-haiku-5-5", client).complete(  # type: ignore[arg-type]
        request(content={"n": 3, "label": "зал"}))
    assert client.messages.calls[0]["messages"][0]["content"] == '{"n": 3, "label": "зал"}'


async def test_blocks_pass_through_and_files_are_capped():
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}
    blocks = [{"type": "text", "text": "что тут"}, image, image, image, image]
    client = FakeClient()
    await AnthropicProvider("claude-haiku-5-5", client).complete(request(content=blocks))  # type: ignore[arg-type]
    sent = client.messages.calls[0]["messages"][0]["content"]
    assert sent[0] == {"type": "text", "text": "что тут"}
    assert sum(1 for b in sent if b["type"] == "image") == 3


def api_error(cls, status, message="boom"):
    http = httpx.Response(status, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    return cls(message, response=http, body=None)


def provider(client):
    return AnthropicProvider("claude-haiku-5-5", client)


@pytest.mark.parametrize("error", [
    api_error(anthropic.RateLimitError, 429),
    api_error(anthropic.InternalServerError, 500),
    api_error(anthropic.InternalServerError, 529, "overloaded"),
    anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com")),
])
async def test_transient_failures_let_the_chain_move_on(error):
    with pytest.raises(ProviderUnavailable):
        await provider(FakeClient(error=error)).complete(request())  # type: ignore[arg-type]


@pytest.mark.parametrize("error", [api_error(anthropic.AuthenticationError, 401),
                                   api_error(anthropic.PermissionDeniedError, 403)])
async def test_a_closed_key_is_loud_and_unavailable(error, caplog):
    with pytest.raises(ProviderUnavailable):
        await provider(FakeClient(error=error)).complete(request())  # type: ignore[arg-type]
    assert any(r.levelname == "ERROR" for r in caplog.records)


@pytest.mark.parametrize("body", [
    {"error": {"message": "Free tier users do not have access to this model.", "type": "no_providers_available"}},
    None,
])
async def test_a_refusal_logs_the_gateways_own_message(body, caplog):
    http = httpx.Response(403, request=httpx.Request("POST", "https://ai-gateway.vercel.sh/v1/messages"))
    error = anthropic.PermissionDeniedError("Free tier users do not have access to this model.", response=http,
                                            body=body)
    with pytest.raises(ProviderUnavailable):
        await provider(FakeClient(error=error)).complete(request())  # type: ignore[arg-type]
    (record,) = [r for r in caplog.records if r.levelname == "ERROR"]
    assert "403" in record.getMessage() and "Free tier users" in record.getMessage()
    assert "closed key" not in record.getMessage()


async def test_a_long_refusal_message_is_cut(caplog):
    error = api_error(anthropic.AuthenticationError, 401, "x" * 1000)
    with pytest.raises(ProviderUnavailable):
        await provider(FakeClient(error=error)).complete(request())  # type: ignore[arg-type]
    assert len(caplog.records[-1].getMessage()) < 400


async def test_an_empty_balance_is_an_exhausted_pool():
    error = api_error(anthropic.BadRequestError, 400, "Your credit balance is too low to access the Anthropic API")
    with pytest.raises(PoolExhausted):
        await provider(FakeClient(error=error)).complete(request())  # type: ignore[arg-type]


async def test_another_bad_request_is_an_llm_error_not_a_fallback():
    client = FakeClient(error=api_error(anthropic.BadRequestError, 400))
    with pytest.raises(LLMError) as raised:
        await provider(client).complete(request())  # type: ignore[arg-type]
    assert not isinstance(raised.value, ProviderUnavailable)


async def test_a_refusal_is_llm_refused_and_still_counted():
    req = request()
    with pytest.raises(LLMRefused):
        await provider(FakeClient(reply(text="", stop="refusal", inp=7, out=0))).complete(req)  # type: ignore[arg-type]
    assert req.usage and req.usage["prompt"] == 7


@pytest.mark.parametrize("bad", ["not json", '{"nope": 1}', "[1]"])
async def test_a_broken_answer_is_an_llm_error(bad):
    with pytest.raises(LLMError):
        await provider(FakeClient(reply(text=bad))).complete(request())  # type: ignore[arg-type]


async def test_a_truncated_answer_is_an_llm_error():
    client = FakeClient(reply(text='{"ok"', stop="max_tokens"))
    with pytest.raises(LLMError, match="output truncated"):
        await provider(client).complete(request())  # type: ignore[arg-type]


async def test_a_gateway_prefixed_claude_name_is_honoured():
    client = FakeClient()
    await AnthropicProvider("claude-haiku-5-5", client).complete(  # type: ignore[arg-type]
        request(model="anthropic/claude-haiku-5-5"))
    assert client.messages.calls[0]["model"] == "anthropic/claude-haiku-5-5"


async def test_the_configured_gateway_model_is_used_as_is():
    client = FakeClient()
    await AnthropicProvider("anthropic/claude-haiku-5-5", client).complete(request(model="GigaChat-2-Pro"))  # type: ignore[arg-type]
    assert client.messages.calls[0]["model"] == "anthropic/claude-haiku-5-5"


def test_base_url_reaches_the_client():
    client = AnthropicProvider("m", api_key="k", base_url="https://ai-gateway.vercel.sh").client
    assert str(client.base_url).startswith("https://ai-gateway.vercel.sh")


async def test_a_schema_without_additional_properties_is_made_strict_for_the_api():
    # the API answers 400 to an object schema that does not close itself (group ask, assistant, reminders, ...)
    loose = {"type": "object", "properties": {"lead": {"type": "string"},
                                              "refs": {"type": "array", "items": {"type": "integer"}}},
             "required": ["lead", "refs"]}
    client = FakeClient(reply(text='{"lead": "x", "refs": []}'))
    assert await provider(client).complete(request(schema=loose)) == {"lead": "x", "refs": []}  # type: ignore[arg-type]
    sent = client.messages.calls[0]["output_config"]["format"]["schema"]
    assert sent["additionalProperties"] is False and sent["required"] == ["lead", "refs"]


async def test_a_bad_request_logs_the_apis_message(caplog):
    error = api_error(anthropic.BadRequestError, 400, "schema is not supported")
    with pytest.raises(LLMError, match="400"):
        await provider(FakeClient(error=error)).complete(request())  # type: ignore[arg-type]
    assert any("schema is not supported" in r.getMessage() for r in caplog.records if r.levelname == "WARNING")


async def test_nested_objects_and_nullable_type_lists_are_closed_too():
    nested = {"type": "object", "properties": {"cards": {"type": "array", "items": {
        "type": "object", "properties": {"date": {"type": ["string", "null"]}}, "required": ["date"]}}},
              "required": ["cards"]}
    client = FakeClient(reply(text='{"cards": []}'))
    await provider(client).complete(request(schema=nested))  # type: ignore[arg-type]
    sent = client.messages.calls[0]["output_config"]["format"]["schema"]
    assert sent["additionalProperties"] is False
    assert sent["properties"]["cards"]["items"]["additionalProperties"] is False
    assert sent["properties"]["cards"]["items"]["properties"]["date"] == {"type": ["string", "null"]}
    assert "additionalProperties" not in nested  # the caller's schema is not touched
