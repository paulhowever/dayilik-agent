"""The setup checker without network: missing config is reported clearly and blocks the launch."""



from planner.config import Settings
from scripts import check_setup
from scripts.check_setup import (
    FAIL,
    OK,
    WARN,
    Result,
    check_icloud,
    check_llm,
    check_telegram,
    report,
    run_checks,
)



def empty() -> Settings:
    return Settings(_env_file=None, bot_token="", gigachat_auth_key=None,
                    icloud_username=None, icloud_app_password=None, mail_accounts="")


async def test_empty_env_blocks_launch_without_touching_the_network():
    results = await run_checks(empty(), [check_telegram, check_llm, check_icloud])
    by_area = {(r.area, r.status) for r in results}
    assert ("Telegram", FAIL) in by_area and ("LLM", FAIL) in by_area
    assert ("iCloud", WARN) in by_area
    text, code = report(results)
    assert code == 1 and "BOT_TOKEN пуст" in text


async def test_check_llm_without_any_key_fails_naming_both():
    (result,) = await check_llm(empty())
    assert result.status == FAIL and "ANTHROPIC_API_KEY" in result.text and "GIGACHAT_AUTH_KEY" in result.text


async def test_check_llm_checks_every_key_that_is_set(monkeypatch):
    import scripts.check_setup as cs

    async def claude(s):
        return Result(OK, "Claude", "ключ принят")

    monkeypatch.setattr(cs, "_check_anthropic", claude)
    results = await check_llm(Settings(_env_file=None, anthropic_api_key="A", gigachat_auth_key=None))
    assert [(r.area, r.status) for r in results] == [("Claude", OK)]


def test_report_without_errors_says_go():
    text, code = report([Result(OK, "Telegram", "бот @x"), Result(WARN, "LLM", "бесплатных ключей нет")])
    assert code == 0 and "можно запускать" in text


async def test_the_calendar_check_prints_no_secret(monkeypatch):
    """The check that touches the network fails with an error that carries the secret: the report must not echo it."""
    def boom(*args, **kwargs):
        raise RuntimeError("rejected abcd-efgh")

    monkeypatch.setattr(check_setup, "_list_calendars", boom)
    settings = Settings(_env_file=None, bot_token="123:SECRET", gigachat_auth_key="GIGASECRET",
                        icloud_username="me@icloud.com", icloud_app_password="abcd-efgh")
    results = await run_checks(settings, [check_icloud])
    assert [r.status for r in results].count(FAIL) == 1  # the failure is reported...
    text, _ = report(results)
    for secret in ("SECRET", "GIGASECRET", "abcd-efgh"):
        assert secret not in text  # ...without the secrets


async def test_check_anthropic_sends_one_structured_request_to_the_gateway(monkeypatch):
    import scripts.check_setup as cs
    from tests.test_anthropic_provider import FakeClient

    made = {}
    fake = FakeClient()

    async def close():
        pass

    fake.close = close  # type: ignore[attr-defined]

    def factory(**kw):
        made.update(kw)
        return fake

    monkeypatch.setattr("anthropic.AsyncAnthropic", factory)
    settings = Settings(_env_file=None, anthropic_api_key="A", anthropic_model="anthropic/x-claude",
                        anthropic_base_url="https://ai-gateway.vercel.sh")
    result = await cs._check_anthropic(settings)
    assert result.status == OK and "ai-gateway.vercel.sh" in result.text
    assert made["base_url"] == "https://ai-gateway.vercel.sh"
    call = fake.messages.calls[0]
    assert call["model"] == "anthropic/x-claude" and call["output_config"]["format"]["type"] == "json_schema"
