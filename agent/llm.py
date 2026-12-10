"""LLM adapter. The model only extracts fields and writes replies; code decides refunds.

Anthropic goes through the official SDK. OpenAI and Groq share one OpenAI-compatible
chat-completions call over httpx, so no second SDK is needed.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import anthropic
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent.policy import Reason
from settings import Settings

TIMEOUT_S = 10.0
MAX_RETRIES = 2
MAX_TOKENS = 2048
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
OPENAI_COMPATIBLE_URLS = {
    "openai": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}


class LLMError(Exception):
    """The provider failed or returned nothing usable. Never carries prompt text or keys."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status  # HTTP status from the provider, for logs


class ParsedRequest(BaseModel):
    """What the model extracts. Code validates and converts it before anything uses it."""

    model_config = ConfigDict(extra="forbid")

    order_number: str | None = Field(
        description="The order number the customer mentions, digits only ('1043' for '#1043'). "
        "null if they give none."
    )
    reason: Reason = Field(
        description="damaged: arrived broken or defective. wrong_item: a different item than "
        "ordered. not_delivered: never arrived. changed_mind: no longer wants it. other: "
        "anything else."
    )
    requested_amount: str | None = Field(
        description="Only if the customer names a specific amount to refund: that amount as a "
        "plain decimal number without currency, e.g. '499.50'. null otherwise, including "
        "for 'a full refund'."
    )


@dataclass
class Usage:
    """Tokens used so far by one adapter (for cost reporting in evals)."""

    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, input_tokens: int, output_tokens: int) -> None:
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens


class LLM(Protocol):
    usage: Usage

    async def extract(self, system: str, text: str) -> ParsedRequest: ...

    async def write(self, system: str, prompt: str) -> str: ...

    async def aclose(self) -> None: ...


class AnthropicLLM:
    def __init__(
        self, api_key: str, model: str, client: anthropic.AsyncAnthropic | None = None
    ) -> None:
        self._model = model
        self.usage = Usage()
        self._client = client or anthropic.AsyncAnthropic(
            api_key=api_key, timeout=TIMEOUT_S, max_retries=MAX_RETRIES
        )

    async def extract(self, system: str, text: str) -> ParsedRequest:
        try:
            msg = await self._client.messages.parse(
                model=self._model,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": text}],
                output_format=ParsedRequest,
            )
        except (anthropic.APIError, ValidationError) as exc:
            raise LLMError(f"anthropic: {type(exc).__name__}") from exc
        self.usage.add(msg.usage.input_tokens, msg.usage.output_tokens)
        if msg.parsed_output is None:
            raise LLMError(f"anthropic: no structured output (stop_reason={msg.stop_reason})")
        return msg.parsed_output

    async def write(self, system: str, prompt: str) -> str:
        try:
            msg = await self._client.messages.create(
                model=self._model,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": prompt}],
            )
        except anthropic.APIError as exc:
            raise LLMError(f"anthropic: {type(exc).__name__}") from exc
        self.usage.add(msg.usage.input_tokens, msg.usage.output_tokens)
        text = "".join(block.text for block in msg.content if block.type == "text").strip()
        if msg.stop_reason in ("refusal", "max_tokens") or not text:
            raise LLMError(f"anthropic: no reply (stop_reason={msg.stop_reason})")
        return text

    async def aclose(self) -> None:
        await self._client.close()


class OpenAICompatibleLLM:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._url = f"{base_url}/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._model = model
        self.usage = Usage()
        self._http = http or httpx.AsyncClient(timeout=TIMEOUT_S)
        self._sleep = sleep

    async def _content(self, body: dict[str, Any]) -> str:
        for attempt in range(MAX_RETRIES + 1):
            last = attempt == MAX_RETRIES
            try:
                resp = await self._http.post(self._url, json=body, headers=self._headers)
            except httpx.TransportError as exc:
                if last:
                    raise LLMError(f"openai-compatible: {type(exc).__name__}") from exc
            else:
                if resp.status_code not in RETRYABLE_STATUS or last:
                    if resp.is_error:
                        raise LLMError(
                            f"openai-compatible: HTTP {resp.status_code}", resp.status_code
                        )
                    data = resp.json()
                    usage = data.get("usage") or {}
                    self.usage.add(usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
                    choice = data["choices"][0]
                    if choice.get("finish_reason") == "length":
                        raise LLMError("openai-compatible: reply cut off at max tokens")
                    if not choice["message"].get("content"):
                        raise LLMError("openai-compatible: empty or refused reply")
                    return str(choice["message"]["content"])
            await self._sleep(0.5 * 2**attempt)
        raise LLMError("openai-compatible: retries exhausted")

    async def extract(self, system: str, text: str) -> ParsedRequest:
        content = await self._content(
            {
                "model": self._model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": text},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "parsed_request",
                        "strict": True,
                        "schema": ParsedRequest.model_json_schema(),
                    },
                },
            }
        )
        try:
            return ParsedRequest.model_validate_json(content)
        except ValidationError as exc:
            raise LLMError("openai-compatible: output failed validation") from exc

    async def write(self, system: str, prompt: str) -> str:
        content = await self._content(
            {
                "model": self._model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": MAX_TOKENS,
            }
        )
        return content.strip()

    async def aclose(self) -> None:
        await self._http.aclose()


def make_llm(settings: Settings) -> LLM:
    key = settings.llm_api_key.get_secret_value()
    if settings.llm_provider == "anthropic":
        return AnthropicLLM(key, settings.llm_model)
    return OpenAICompatibleLLM(
        OPENAI_COMPATIBLE_URLS[settings.llm_provider], key, settings.llm_model
    )
