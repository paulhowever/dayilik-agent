import pytest

from planner.llm import LLMError, ProviderUnavailable
from planner.llm.base import parse_json_object
from planner.services.assistant import _BROKEN_OUTPUT_RE

SCHEMA = {"type": "object", "required": ["a"]}


def test_parse_json_object_strips_fences():
    assert parse_json_object('```json\n{"a": 1}\n```', SCHEMA, LLMError, "t") == {"a": 1}
    assert parse_json_object('```\n{"a": 1}\n```', SCHEMA, LLMError, "t") == {"a": 1}  # a fence without the tag
    assert parse_json_object('  {"a": 1}\n', SCHEMA, LLMError, "t") == {"a": 1}


@pytest.mark.parametrize("text", ["not json", "5", "[1]", '"s"', '{"b": 1}'])
def test_parse_json_object_rejects_bad_output(text):
    with pytest.raises(ProviderUnavailable):
        parse_json_object(text, SCHEMA, ProviderUnavailable, "t")


BROKEN = ["", "not json", "5", "[1]", '"s"', "null", "true", '{"b": 1}', "{}", '{"a": 1, "b": "хв',
          '```json\n[1]\n```', '{"a": 1}{"a": 2}']


@pytest.mark.parametrize("text", BROKEN)
def test_every_unusable_reply_raises_the_class_it_was_given_and_says_it_the_way_the_assistant_retries(text):
    # services/assistant.py retries a model's broken answer by looking for these phrases in the message; a rewording
    # here would turn the retry off without a single test noticing.
    with pytest.raises(LLMError) as info:
        parse_json_object(text, SCHEMA, LLMError, "parse: gigachat")
    assert type(info.value) is LLMError  # not a subclass: ProviderUnavailable would start the fallback and the pause
    assert _BROKEN_OUTPUT_RE.search(str(info.value)), str(info.value)


@pytest.mark.parametrize("text", [{"a": 1}, [1], 5, None], ids=["dict", "list", "int", "None"])
@pytest.mark.xfail(strict=True, reason="a reply that is not text escapes as AttributeError instead of LLMError")
def test_a_reply_that_is_not_text_is_an_llm_error(text):
    with pytest.raises(LLMError):
        parse_json_object(text, SCHEMA, LLMError, "t")
