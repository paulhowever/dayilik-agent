"""GigaChat adapter against a mocked HTTP API (no network)."""

import base64
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from planner.llm import LLM, BudgetExceeded, GigaChatProvider, LLMError, LLMRefused, LLMRequest, ProviderUnavailable
from planner.llm.base import PoolExhausted
from planner.llm.gigachat_provider import ssl_context
from planner.llm.schema import adapt_schema, restore_nulls
from planner.models import IncomingMessage
from planner.repo import GlossaryRepo, UsageRepo
from planner.services.assistant import _BROKEN_OUTPUT_RE
from planner.services.parse import PARSE_SCHEMA, Parser
from planner.text.segment import segment_message

MSK = ZoneInfo("Europe/Moscow")
NULLABLE = {"anyOf": [{"type": "string"}, {"type": "null"}]}
SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "stage": {"anyOf": [{"type": "string", "enum": ["do", "defend"]}, {"type": "null"}]},
        "closes_item_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "items": {"type": "array", "items": {"type": "object", "properties": {"date": NULLABLE},
                                              "required": ["date"], "additionalProperties": False}},
        "effect": {"anyOf": [{"type": "null"}, {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["set_itmo_day"]}, "value": {"type": "string"}},
            "required": ["kind", "value"], "additionalProperties": False}]},
    },
    "required": ["title", "stage", "closes_item_id", "items", "effect"],
    "additionalProperties": False,
}


class FakeGiga:
    """Records requests and answers like the GigaChat REST API."""

    def __init__(self, answer=None, finish="stop", chat_status=200, precached=0):
        self.requests: list[httpx.Request] = []
        self.answer = answer if answer is not None else {"ok": True}
        self.finish = finish
        self.chat_status = chat_status
        self.precached = precached
        self.session_status = 200  # what a chat request with X-Session-ID gets (400: the API refuses the header)
        self.tokens_issued = 0
        self.fail_first_chat_with_401 = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/oauth"):
            self.tokens_issued += 1
            return httpx.Response(200, json={"access_token": f"tok{self.tokens_issued}", "expires_at": 2_000_000_000})
        if path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "GigaChat-3-Ultra"}, {"id": "GigaChat-2-Max"}, {}]})
        if path.endswith("/files"):
            return httpx.Response(200, json={"id": "file-1", "object": "file"})
        if path.endswith("/delete"):
            return httpx.Response(200, json={"deleted": True})
        if path.endswith("/chat/completions"):
            if self.fail_first_chat_with_401:
                self.fail_first_chat_with_401 = False
                return httpx.Response(401, json={"message": "token expired"})
            if "X-Session-ID" in request.headers and self.session_status != 200:
                return httpx.Response(self.session_status, json={"message": "bad header"})
            if self.chat_status != 200:
                return httpx.Response(self.chat_status, json={"message": "nope"})
            content = self.answer if isinstance(self.answer, str) else json.dumps(self.answer, ensure_ascii=False)
            return httpx.Response(200, json={"model": json.loads(request.content)["model"], "choices": [
                {"message": {"role": "assistant", "content": content}, "index": 0, "finish_reason": self.finish}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150,
                          "precached_prompt_tokens": self.precached}})
        return httpx.Response(404)

    def chat_bodies(self):
        return [json.loads(r.content) for r in self.requests if r.url.path.endswith("/chat/completions")]


def provider(fake: FakeGiga, now=lambda: 1_900_000_000.0) -> GigaChatProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    p = GigaChatProvider("BASE64KEY", client=client, now=now)
    p.retry_delay = 0
    return p


def req(schema=None, content="текст", task="parse") -> LLMRequest:
    return LLMRequest(task, "system prompt", content, schema or {"type": "object", "properties": {}, "required": []})


def test_schema_adaptation_and_null_restore():
    adapted, paths = adapt_schema(SCHEMA)
    dumped = json.dumps(adapted)
    assert "anyOf" not in dumped
    assert adapted["properties"]["stage"]["enum"] == ["do", "defend", ""]
    assert adapted["properties"]["closes_item_id"]["type"] == "integer"
    assert adapted["properties"]["effect"]["properties"]["kind"]["enum"] == ["set_itmo_day", ""]
    data = {"title": "x", "stage": "", "closes_item_id": 0, "items": [{"date": ""}, {"date": "2026-11-09"}],
            "effect": {"kind": "", "value": ""}}
    assert restore_nulls(data, paths) == {"title": "x", "stage": None, "closes_item_id": None,
                                          "items": [{"date": None}, {"date": "2026-11-09"}], "effect": None}
    kept = restore_nulls({"title": "y", "stage": "do", "closes_item_id": 7, "items": [],
                          "effect": {"kind": "set_itmo_day", "value": "sun"}}, paths)
    assert kept["stage"] == "do" and kept["closes_item_id"] == 7 and kept["effect"]["value"] == "sun"


async def test_token_is_fetched_once_and_sent_as_bearer():
    fake = FakeGiga()
    p = provider(fake)
    await p.complete(req())
    await p.complete(req())
    assert fake.tokens_issued == 1
    oauth = fake.requests[0]
    assert oauth.headers["Authorization"] == "Basic BASE64KEY" and len(oauth.headers["RqUID"]) == 36
    assert b"scope=GIGACHAT_API_PERS" in oauth.content
    chat = [r for r in fake.requests if r.url.path.endswith("/chat/completions")][0]
    assert chat.headers["Authorization"] == "Bearer tok1"
    assert str(chat.url) == "https://api.giga.chat/v1/chat/completions"


async def test_expired_token_is_refreshed():
    clock = {"now": 1_900_000_000.0}
    fake = FakeGiga()
    p = provider(fake, now=lambda: clock["now"])
    await p.complete(req())
    clock["now"] = 2_000_000_000.0  # past expires_at
    await p.complete(req())
    assert fake.tokens_issued == 2


async def test_401_on_chat_refreshes_once():
    fake = FakeGiga()
    fake.fail_first_chat_with_401 = True
    assert await provider(fake).complete(req()) == {"ok": True}
    assert fake.tokens_issued == 2


async def test_request_uses_strict_json_schema_and_model_per_task():
    fake = FakeGiga(answer={"title": "лаба", "stage": "", "closes_item_id": 0, "items": [], "effect": None})
    p = GigaChatProvider("K", client=httpx.AsyncClient(transport=httpx.MockTransport(fake)),
                         now=lambda: 1_900_000_000.0, task_models={"weekly_review": "GigaChat-2-Max"},
                         model="GigaChat-2-Pro")
    result = await p.complete(req(SCHEMA))
    assert result["stage"] is None and result["closes_item_id"] is None and result["effect"] is None
    body = fake.chat_bodies()[0]
    assert body["model"] == "GigaChat-2-Pro"
    assert body["response_format"]["type"] == "json_schema" and body["response_format"]["strict"] is True
    assert body["messages"][0] == {"role": "system", "content": "system prompt"}
    await p.complete(req(task="weekly_review"))
    assert fake.chat_bodies()[1]["model"] == "GigaChat-2-Max"


def kind(exc: BaseException) -> str:
    """Which of the four public families an exception belongs to; the name of its own class when none (a raw KeyError
    escaping the provider). `error` includes the private subclass for a refused request."""
    if isinstance(exc, LLMRefused):
        return "refused"
    if isinstance(exc, BudgetExceeded):
        return "budget"
    if isinstance(exc, PoolExhausted):
        return "pool"
    if isinstance(exc, ProviderUnavailable):
        return "unavailable"
    if isinstance(exc, LLMError):
        return "error"
    return type(exc).__name__


def scripted(*, oauth=None, chat=None, upload=None) -> GigaChatProvider:
    """A provider whose oauth / chat / upload answers come from the given zero-argument factories (a Response, or an
    exception to raise); everything else answers like FakeGiga."""
    fake = FakeGiga()

    def handler(request: httpx.Request) -> httpx.Response:
        for suffix, factory in (("/oauth", oauth), ("/chat/completions", chat), ("/files", upload)):
            if factory is not None and request.url.path.endswith(suffix):
                answer = factory()
                if isinstance(answer, BaseException):
                    raise answer
                return answer
        return fake(request)

    p = GigaChatProvider("BASE64KEY", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                         now=lambda: 1_900_000_000.0)
    p.retry_delay = 0
    return p


def chat_says(content, finish="stop"):
    """A 200 chat answer whose message content is `content` (any JSON value)."""
    return lambda: httpx.Response(200, json={"model": "m", "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                                             "choices": [{"message": {"role": "assistant", "content": content},
                                                          "index": 0, "finish_reason": finish}]})


def returns(status=200, **kwargs):
    return lambda: httpx.Response(status, **kwargs)


def raises(exc: BaseException):
    return lambda: exc


IMAGE = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                     "data": base64.b64encode(b"\x89PNG...").decode()}}
D6 = pytest.mark.xfail(strict=True, reason="a 402 on the file upload escapes as the private _PoolExhausted, "
                                           "not «пулы пусты»")
D7 = pytest.mark.xfail(strict=True, reason="a malformed provider reply escapes as AttributeError / TypeError / "
                                           "KeyError instead of LLMError")
EITHER = ("error", "unavailable")  # a broken oauth or upload answer: the outage and the refusal both end in one ⚠️ line

# (what the provider is given, the family that must come out, whether the assistant's _BROKEN_OUTPUT_RE retries it)
REPLIES = [
    # the HTTP status of the chat call
    pytest.param({"chat": returns(429)}, "unavailable", None, id="chat 429 twice"),
    pytest.param({"chat": returns(500)}, "unavailable", None, id="chat 500"),
    pytest.param({"chat": returns(503)}, "unavailable", None, id="chat 503"),
    pytest.param({"chat": raises(httpx.ReadTimeout("slow"))}, "unavailable", None, id="chat read timeout"),
    pytest.param({"chat": raises(httpx.ConnectError("no route"))}, "unavailable", None, id="chat connect error"),
    pytest.param({"chat": returns(402)}, "pool", None, id="chat 402, no model left"),
    pytest.param({"chat": returns(400)}, "error", False, id="chat 400"),
    pytest.param({"chat": returns(422)}, "error", False, id="chat 422"),
    pytest.param({"chat": returns(404)}, "error", False, id="chat 404"),
    pytest.param({"chat": returns(401)}, "error", False, id="chat 401 after a refresh"),
    # what the model said
    pytest.param({"chat": chat_says("", "blacklist")}, "refused", None, id="blacklist"),
    pytest.param({"chat": chat_says('{"a": 1, "b": "хв', "length")}, "error", False, id="truncated by length"),
    pytest.param({"chat": chat_says("not json")}, "error", True, id="content not json"),
    pytest.param({"chat": chat_says('{"a": 1, "b": "хв')}, "error", True, id="content cut off, finish stop"),
    pytest.param({"chat": chat_says("[1, 2]")}, "error", True, id="content a json list"),
    pytest.param({"chat": chat_says("5")}, "error", True, id="content a json number"),
    pytest.param({"chat": chat_says('{"b": 1}')}, "error", True, id="content without a required key"),
    pytest.param({"chat": chat_says(None)}, "error", True, id="content null"),
    pytest.param({"chat": chat_says("")}, "error", True, id="content empty"),
    pytest.param({"chat": chat_says("", "error")}, "error", True, id="finish error"),
    pytest.param({"chat": chat_says({"a": 1})}, "error", True, id="content an object", marks=D7),
    pytest.param({"chat": chat_says([1])}, "error", True, id="content a list", marks=D7),
    pytest.param({"chat": chat_says(5)}, "error", True, id="content a number", marks=D7),
    # the shape of the body
    pytest.param({"chat": returns(content=b"<html>502</html>")}, "error", True, id="html body"),
    pytest.param({"chat": returns(content=b"")}, "error", True, id="empty body"),
    pytest.param({"chat": returns(json={"status": 500})}, "error", True, id="no choices"),
    pytest.param({"chat": returns(json={"choices": []})}, "error", True, id="choices empty"),
    pytest.param({"chat": returns(json=[1, 2])}, "error", True, id="body a list", marks=D7),
    pytest.param({"chat": returns(content=b"null")}, "error", True, id="body null", marks=D7),
    pytest.param({"chat": returns(json="x")}, "error", True, id="body a string", marks=D7),
    pytest.param({"chat": returns(json={"choices": [None]})}, "error", True, id="choices [null]", marks=D7),
    pytest.param({"chat": returns(json={"choices": ["x"]})}, "error", True, id="choices ['x']", marks=D7),
    pytest.param({"chat": returns(json={"choices": [{"message": "x"}]})}, "error", True, id="message a string",
                 marks=D7),
    # the token
    pytest.param({"oauth": returns(401)}, "error", None, id="oauth 401: a bad key is not an outage"),
    pytest.param({"oauth": returns(403)}, "error", None, id="oauth 403"),
    pytest.param({"oauth": returns(500)}, "unavailable", None, id="oauth 500"),
    pytest.param({"oauth": returns(429)}, "unavailable", None, id="oauth 429"),
    pytest.param({"oauth": raises(httpx.ReadTimeout("slow"))}, "unavailable", None, id="oauth timeout"),
    pytest.param({"oauth": returns(json={})}, EITHER, None, id="oauth 200 without a token", marks=D7),
    pytest.param({"oauth": returns(content=b"<html>")}, EITHER, None, id="oauth 200 html", marks=D7),
    pytest.param({"oauth": returns(json=[])}, EITHER, None, id="oauth 200 a list", marks=D7),
    pytest.param({"oauth": returns(json={"access_token": "t", "expires_at": "soon"})}, EITHER, None,
                 id="oauth 200 expires_at not a number", marks=D7),
    # the file upload (a photo or a PDF)
    pytest.param({"upload": returns(500)}, "unavailable", None, id="upload 500"),
    pytest.param({"upload": returns(429)}, "unavailable", None, id="upload 429"),
    pytest.param({"upload": raises(httpx.ReadTimeout("slow"))}, "unavailable", None, id="upload timeout"),
    pytest.param({"upload": returns(422)}, "error", None, id="upload 422"),
    pytest.param({"upload": returns(402)}, "pool", None, id="upload 402", marks=D6),
    pytest.param({"upload": returns(json={"object": "file"})}, EITHER, None, id="upload 200 without an id",
                 marks=D7),
    pytest.param({"upload": returns(content=b"<html>")}, EITHER, None, id="upload 200 html", marks=D7),
    pytest.param({"upload": returns(json=[])}, EITHER, None, id="upload 200 a list", marks=D7),
]
SCHEMA_A = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}


async def _fail_with(setup) -> BaseException:
    with pytest.raises(Exception) as info:
        await scripted(**setup).complete(req(SCHEMA_A, content=[IMAGE, {"type": "text", "text": "подпись"}]))
    return info.value


@pytest.mark.parametrize(("setup", "family", "retried"), REPLIES)
async def test_whatever_the_provider_answers_only_the_four_llm_exceptions_come_out(setup, family, retried):
    exc = await _fail_with(setup)
    assert kind(exc) in ((family,) if isinstance(family, str) else family), repr(exc)


@pytest.mark.parametrize(("setup", "family", "retried"), [r for r in REPLIES if r.values[2] is not None])
async def test_the_assistant_retries_a_broken_reply_and_nothing_else(setup, family, retried):
    # services/assistant.py asks `_BROKEN_OUTPUT_RE` of the message: a reworded error would silently turn the retry
    # off, a refusal or a cut-off answer matching it would be paid for twice.
    exc = await _fail_with(setup)
    assert kind(exc) == "error", repr(exc)
    assert bool(_BROKEN_OUTPUT_RE.search(str(exc))) is retried, str(exc)


async def test_bad_authorization_key_is_not_retried_as_outage():
    def handler(request):
        return httpx.Response(401, json={"message": "bad key"})

    p = GigaChatProvider("WRONG", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(LLMError) as info:
        await p.complete(req())
    assert not isinstance(info.value, ProviderUnavailable)


async def test_photo_is_uploaded_attached_and_deleted():
    fake = FakeGiga()
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": base64.b64encode(b"\x89PNG...").decode()}}
    await provider(fake).complete(req(content=[image, {"type": "text", "text": "подпись: справка"}]))
    paths = [r.url.path for r in fake.requests]
    assert paths == ["/api/v2/oauth", "/v1/files", "/v1/chat/completions", "/v1/files/file-1/delete"]
    upload = fake.requests[1]
    assert b'name="purpose"' in upload.content and b"general" in upload.content
    user = fake.chat_bodies()[0]["messages"][1]
    assert user == {"role": "user", "content": "подпись: справка", "attachments": ["file-1"]}


async def test_paid_fallback_to_the_second_provider(db, clock):
    class Backup:
        name, paid = "backup", True

        async def complete(self, r):
            return {"from": "backup"}

    giga = provider(FakeGiga(chat_status=503))
    llm = LLM(providers={"gigachat": giga, "backup": Backup()}, usage=UsageRepo(db),
              clock=clock, paid_daily_limit=10, paid_order=["gigachat", "backup"])
    assert await llm.complete("parse", {}, "text", system="s", content="x") == {"from": "backup"}
    assert await llm.paid_calls_today() == 2  # both attempts count toward the daily ceiling


async def test_parser_end_to_end_with_gigachat(db, clock):
    fake = FakeGiga(answer={"items": [
        {"segment": 0, "type": "deadline", "title": "лаба 3", "date": "2026-10-23", "start_time": "",
         "end_date": "", "end_time": "", "topic_guess": "itmo", "subject": "", "stage": "", "confidence": 0.9}],
        "skipped": []})
    llm = LLM(providers={"gigachat": provider(fake)}, usage=UsageRepo(db), clock=clock,
              paid_daily_limit=10)
    parser = Parser(llm=llm, glossary=GlossaryRepo(db), clock=clock)
    msg = IncomingMessage(chat_id=-1, msg_id=1, thread_id=20, date=datetime(2026, 10, 16, 12, tzinfo=MSK),
                          text="лаба 3 до пт", topic="itmo")
    segments = segment_message(msg.text)
    result = await parser.parse(msg, segments, segments)
    (draft,) = result.drafts
    assert result.fallback is None
    assert draft.item.title == "лаба 3" and draft.item.all_day and draft.item.start_at.day == 23
    assert draft.item.stage is None and draft.item.subject is None
    sent_schema = fake.chat_bodies()[0]["response_format"]["schema"]
    assert "anyOf" not in json.dumps(sent_schema)
    assert PARSE_SCHEMA["properties"]["items"]["items"]["properties"]["stage"]["anyOf"]  # original untouched


def test_bundled_russian_root_ca_is_loaded():
    names = [dict(x[0] for x in c["subject"]).get("commonName") for c in ssl_context().get_ca_certs()]
    assert "Russian Trusted Root CA" in names


async def test_a_single_429_is_retried():
    fake = FakeGiga(answer={"ok": True})
    statuses = iter([429])
    original = fake.__call__

    def flaky(request):
        if request.url.path.endswith("/chat/completions"):
            status = next(statuses, None)
            if status is not None:
                fake.requests.append(request)
                return httpx.Response(status, json={})
        return original(request)

    p = GigaChatProvider("BASE64KEY", client=httpx.AsyncClient(transport=httpx.MockTransport(flaky)),
                         now=lambda: 1_900_000_000.0)
    p.retry_delay = 0
    assert await p.complete(req()) == {"ok": True}


async def test_concurrent_requests_go_one_at_a_time():
    import asyncio

    inflight = {"now": 0, "max": 0}
    fake = FakeGiga(answer={"ok": True})

    async def handler(request):
        if request.url.path.endswith("/chat/completions"):
            inflight["now"] += 1
            inflight["max"] = max(inflight["max"], inflight["now"])
            await asyncio.sleep(0.01)
            inflight["now"] -= 1
        return fake(request)

    p = GigaChatProvider("BASE64KEY", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                         now=lambda: 1_900_000_000.0)
    await asyncio.gather(*(p.complete(req()) for _ in range(3)))
    assert inflight["max"] == 1


async def test_an_empty_token_pool_moves_to_the_next_model():
    import json as _json

    fake = FakeGiga(answer={"ok": True})
    original = fake.__call__
    asked = []

    def pools(request):
        if request.url.path.endswith("/chat/completions"):
            model = _json.loads(request.content)["model"]
            asked.append(model)
            if model == "GigaChat-3-Ultra":
                return httpx.Response(402, json={"message": "Payment Required"})
        return original(request)

    p = GigaChatProvider("BASE64KEY", model="GigaChat-3-Ultra", fallback_models=("GigaChat-2-Max",),
                         client=httpx.AsyncClient(transport=httpx.MockTransport(pools)), now=lambda: 1_900_000_000.0)
    assert await p.complete(req()) == {"ok": True}
    assert await p.complete(req()) == {"ok": True}
    assert asked == ["GigaChat-3-Ultra", "GigaChat-2-Max", "GigaChat-2-Max"]  # the empty pool is not asked again


async def test_album_sends_up_to_three_files_and_deletes_them_all():
    fake = FakeGiga()
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": base64.b64encode(b"\x89PNG...").decode()}}
    await provider(fake).complete(req(content=[image] * 4 + [{"type": "text", "text": "альбом"}]))
    paths = [r.url.path for r in fake.requests]
    assert paths.count("/v1/files") == 3 and paths.count("/v1/files/file-1/delete") == 3
    messages = fake.chat_bodies()[0]["messages"]  # GigaChat takes one image per message: one file per message
    assert [m.get("attachments") for m in messages[1:]] == [["file-1"]] * 3
    assert messages[-1]["content"] == "альбом" and messages[1]["content"] == "Файл 1 из 3"


async def test_a_failed_upload_in_an_album_deletes_the_files_already_uploaded():
    fake = FakeGiga()
    real = fake.__call__
    uploads = []

    def second_upload_fails(request):
        if request.url.path.endswith("/files"):
            uploads.append(request)
            if len(uploads) == 2:
                fake.requests.append(request)
                return httpx.Response(500, json={"message": "down"})
        return real(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(second_upload_fails))
    p = GigaChatProvider("BASE64KEY", client=client, now=lambda: 1_900_000_000.0)
    p.retry_delay = 0
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": base64.b64encode(b"\x89PNG...").decode()}}
    with pytest.raises(ProviderUnavailable):
        await p.complete(req(content=[image, image, {"type": "text", "text": "альбом"}]))
    paths = [r.url.path for r in fake.requests]
    assert "/v1/files/file-1/delete" in paths and "/v1/chat/completions" not in paths


async def test_a_402_on_deleting_a_file_still_deletes_the_others_and_keeps_the_answer():
    """A pool error on a delete must not hide the answer or leave the other files at Sber."""
    fake = FakeGiga()
    real = fake.__call__
    deletes = []

    def first_delete_402(request):
        if request.url.path.endswith("/delete"):
            deletes.append(request)
            if len(deletes) == 1:
                fake.requests.append(request)
                return httpx.Response(402, json={"message": "Payment Required"})
        return real(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(first_delete_402))
    p = GigaChatProvider("BASE64KEY", client=client, now=lambda: 1_900_000_000.0)
    p.retry_delay = 0
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": base64.b64encode(b"\x89PNG...").decode()}}
    assert await p.complete(req(content=[image, image, {"type": "text", "text": "альбом"}])) == {"ok": True}
    assert len(deletes) == 2
