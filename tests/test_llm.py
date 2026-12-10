"""LLM adapter: request shapes, retries and failure handling, with no network."""

import json
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import httpx
import pytest
import respx

from agent.llm import AnthropicLLM, LLMError, OpenAICompatibleLLM, ParsedRequest, make_llm
from settings import Settings

URL = "https://llm.test/v1/chat/completions"
GOOD = {"order_number": "1043", "reason": "damaged", "requested_amount": None}

USAGE = SimpleNamespace(input_tokens=120, output_tokens=30)


def chat_reply(content: str | None) -> dict[str, Any]:
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


async def no_sleep(_: float) -> None:
    return None


def openai_llm() -> OpenAICompatibleLLM:
    return OpenAICompatibleLLM("https://llm.test/v1", "key-123", "small", sleep=no_sleep)


@respx.mock
async def test_openai_extract_sends_strict_schema_and_auth() -> None:
    route = respx.post(URL).respond(json=chat_reply(json.dumps(GOOD)))
    result = await openai_llm().extract("sys", "text")
    assert result == ParsedRequest.model_validate(GOOD)
    request = route.calls[0].request
    assert request.headers["Authorization"] == "Bearer key-123"
    body = json.loads(request.content)
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["messages"][0] == {"role": "system", "content": "sys"}


@respx.mock
async def test_openai_retries_429_then_succeeds() -> None:
    route = respx.post(URL)
    route.side_effect = [httpx.Response(429), httpx.Response(200, json=chat_reply("hello "))]
    assert await openai_llm().write("sys", "facts") == "hello"
    assert route.call_count == 2


@respx.mock
async def test_openai_gives_up_after_two_retries() -> None:
    route = respx.post(URL).respond(503)
    with pytest.raises(LLMError, match="HTTP 503"):
        await openai_llm().write("sys", "facts")
    assert route.call_count == 3


@respx.mock
async def test_openai_transport_errors_become_llm_errors() -> None:
    respx.post(URL).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(LLMError):
        await openai_llm().write("sys", "facts")


@respx.mock
@pytest.mark.parametrize("content", ['{"order_number": 5}', "not json", None])
async def test_openai_bad_output_is_an_error(content: str | None) -> None:
    respx.post(URL).respond(json=chat_reply(content))
    with pytest.raises(LLMError):
        await openai_llm().extract("sys", "text")


class FakeMessages:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def _respond(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response

    parse = _respond
    create = _respond


def anthropic_llm(messages: FakeMessages) -> AnthropicLLM:
    client = SimpleNamespace(messages=messages)
    return AnthropicLLM("key", "claude-haiku-5-5", client=cast(anthropic.AsyncAnthropic, client))


async def test_anthropic_extract_uses_pydantic_output_format() -> None:
    expected = ParsedRequest.model_validate(GOOD)
    messages = FakeMessages(
        SimpleNamespace(parsed_output=expected, stop_reason="end_turn", usage=USAGE)
    )
    llm = anthropic_llm(messages)
    assert await llm.extract("sys", "text") == expected
    assert (llm.usage.input_tokens, llm.usage.output_tokens) == (120, 30)
    assert messages.calls[0]["output_format"] is ParsedRequest
    assert messages.calls[0]["model"] == "claude-haiku-5-5"


async def test_anthropic_refusal_or_missing_output_is_an_error() -> None:
    messages = FakeMessages(SimpleNamespace(parsed_output=None, stop_reason="refusal", usage=USAGE))
    with pytest.raises(LLMError, match="refusal"):
        await anthropic_llm(messages).extract("sys", "text")


async def test_anthropic_api_errors_become_llm_errors() -> None:
    error = anthropic.APIConnectionError(request=cast(Any, None))
    with pytest.raises(LLMError, match="APIConnectionError"):
        await anthropic_llm(FakeMessages(error=error)).write("sys", "facts")


async def test_anthropic_write_joins_text_blocks() -> None:
    blocks = [
        SimpleNamespace(type="thinking", thinking=""),
        SimpleNamespace(type="text", text="Hello "),
        SimpleNamespace(type="text", text="there."),
    ]
    messages = FakeMessages(SimpleNamespace(content=blocks, stop_reason="end_turn", usage=USAGE))
    assert await anthropic_llm(messages).write("sys", "facts") == "Hello there."


@pytest.mark.parametrize(
    ("provider", "kind"),
    [
        ("anthropic", AnthropicLLM),
        ("openai", OpenAICompatibleLLM),
        ("groq", OpenAICompatibleLLM),
        ("gemini", OpenAICompatibleLLM),
    ],
)
def test_make_llm_picks_provider(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, provider: str, kind: type
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", provider)
    assert isinstance(make_llm(Settings()), kind)


@respx.mock
async def test_openai_truncated_reply_is_an_error() -> None:
    reply = chat_reply("Dear cust")
    reply["choices"][0]["finish_reason"] = "length"
    respx.post(URL).respond(json=reply)
    with pytest.raises(LLMError, match="max tokens"):
        await openai_llm().write("sys", "facts")


async def test_anthropic_truncated_reply_is_an_error() -> None:
    blocks = [SimpleNamespace(type="text", text="Dear cust")]
    messages = FakeMessages(SimpleNamespace(content=blocks, stop_reason="max_tokens", usage=USAGE))
    with pytest.raises(LLMError):
        await anthropic_llm(messages).write("sys", "facts")


@respx.mock
async def test_openai_counts_token_usage() -> None:
    reply = chat_reply("Dear customer")
    reply["usage"] = {"prompt_tokens": 50, "completion_tokens": 7}
    respx.post(URL).respond(json=reply)
    llm = openai_llm()
    await llm.write("sys", "facts")
    await llm.write("sys", "facts")
    assert (llm.usage.input_tokens, llm.usage.output_tokens) == (100, 14)


@respx.mock
async def test_gemini_goes_to_its_openai_compatible_endpoint(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_MODEL", "gemini-3.8-flash")
    route = respx.post(
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    ).respond(json=chat_reply(json.dumps(GOOD)))
    llm = make_llm(Settings())
    assert await llm.extract("sys", "text") == ParsedRequest.model_validate(GOOD)
    body = json.loads(route.calls[0].request.content)
    assert body["model"] == "gemini-3.8-flash"
    assert body["response_format"]["type"] == "json_schema"
    await llm.aclose()
