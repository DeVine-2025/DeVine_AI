from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import anthropic
import httpx
import httpx2
import openai
import pytest
from google.genai import errors as genai_errors
from google.genai import types

from app.llm.base import LlmRequest
from app.llm.claude_client import ClaudeClient
from app.llm.errors import (
    LlmOutputError,
    LlmRefusalError,
    LlmRequestError,
    LlmTransientError,
    LlmTruncatedError,
)
from app.llm.gemini_client import GeminiClient
from app.llm.openai_client import OpenAiClient
from app.llm.strict_schema import to_strict_schema
from app.services.orchestration.schemas.feature_schema import FEATURE_SCHEMA
from app.services.orchestration.schemas.insight_schema import INSIGHT_SCHEMA

SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
REQUEST = LlmRequest("test", "system", "prompt", SCHEMA, 5, 10)


def gemini(result):
    client = GeminiClient("g", "key")
    client._client = MagicMock()
    client._client.aio.models.generate_content = AsyncMock(side_effect=[result])
    return client


def claude(result):
    client = ClaudeClient("c", "key")
    client._client = MagicMock()
    stream = client._client.messages.stream.return_value
    stream.__aenter__.return_value.get_final_message = AsyncMock(side_effect=[result])
    stream.__aexit__.return_value = False
    return client


def gpt(result):
    client = OpenAiClient("o", "key")
    client._client = MagicMock()
    client._client.responses.create = AsyncMock(side_effect=[result])
    return client


def gemini_response(reason="STOP", text='{"a": "1"}'):
    return NS(
        candidates=[NS(finish_reason=types.FinishReason[reason])],
        text=text,
        model_version="served",
        usage_metadata=NS(prompt_token_count=10, candidates_token_count=5, thoughts_token_count=7),
    )


def claude_response(reason="end_turn", text='{"a": "1"}'):
    content = [NS(type="thinking")] + ([NS(type="text", text=text)] if text else [])
    return NS(model="served", stop_reason=reason, content=content, usage=NS(input_tokens=10, output_tokens=12))


def gpt_response(status="completed", reason=None, part="output_text", text='{"a": "1"}'):
    return NS(
        status=status,
        incomplete_details=NS(reason=reason) if reason else None,
        output=[NS(type="reasoning"), NS(type="message", content=[NS(type=part)])],
        output_text=text,
        model="served",
        usage=NS(input_tokens=10, output_tokens=12),
    )


def claude_error(status):
    response = httpx2.Response(status, request=httpx2.Request("POST", "http://test"))
    return anthropic.APIStatusError("error", response=response, body=None)


def gpt_error(status):
    response = httpx.Response(status, request=httpx.Request("POST", "http://test"))
    return openai.APIStatusError("error", response=response, body=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("client", [
    gemini(gemini_response()), claude(claude_response()), gpt(gpt_response()),
], ids=["gemini", "claude", "openai"])
async def test_success_normalizes_text_and_usage(client):
    completion = await client.complete(REQUEST)

    assert completion.text == '{"a": "1"}'
    assert completion.model == "served"
    assert (completion.usage.input_tokens, completion.usage.output_tokens) == (10, 12)


@pytest.mark.asyncio
@pytest.mark.parametrize("client, expected", [
    (gemini(gemini_response("MAX_TOKENS")), LlmTruncatedError),
    (gemini(gemini_response("SAFETY", None)), LlmRefusalError),
    (gemini(NS(candidates=None, text=None, usage_metadata=None)), LlmRefusalError),
    (gemini(genai_errors.ClientError(429, {})), LlmTransientError),
    (gemini(genai_errors.ServerError(503, {})), LlmTransientError),
    (gemini(genai_errors.ClientError(404, {})), LlmRequestError),
    (gemini(httpx.ConnectError("down")), LlmTransientError),
    (claude(claude_response("max_tokens")), LlmTruncatedError),
    (claude(claude_response("refusal", None)), LlmRefusalError),
    (claude(claude_response("schema_enforcement_failed")), LlmOutputError),
    (claude(claude_error(429)), LlmTransientError),
    (claude(claude_error(529)), LlmTransientError),
    (claude(claude_error(400)), LlmRequestError),
    (claude(anthropic.APIConnectionError(request=httpx2.Request("POST", "http://test"))), LlmTransientError),
    (gpt(gpt_response("incomplete", "max_output_tokens")), LlmTruncatedError),
    (gpt(gpt_response("incomplete", "content_filter")), LlmRefusalError),
    (gpt(gpt_response(part="refusal", text="")), LlmRefusalError),
    (gpt(gpt_response("failed")), LlmOutputError),
    (gpt(gpt_error(429)), LlmTransientError),
    (gpt(gpt_error(401)), LlmRequestError),
    (gpt(openai.APIConnectionError(request=httpx.Request("POST", "http://test"))), LlmTransientError),
])
async def test_failures_map_to_common_errors(client, expected):
    with pytest.raises(expected):
        await client.complete(REQUEST)


def assert_strict(schema):
    if schema["type"] == "object":
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        for child in schema["properties"].values():
            assert_strict(child)
    if schema["type"] == "array":
        assert_strict(schema["items"])


@pytest.mark.parametrize("schema", [FEATURE_SCHEMA, INSIGHT_SCHEMA])
def test_strict_schema_closes_every_object_without_touching_original(schema):
    assert_strict(to_strict_schema(schema))
    assert "additionalProperties" not in schema


@pytest.mark.asyncio
async def test_claude_error_in_the_middle_of_a_stream_is_transient():
    event = 'event: error\ndata: {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}\n\n'
    client = ClaudeClient("claude-model", "key")
    client._client = anthropic.AsyncAnthropic(
        api_key="key", max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(
            lambda request: httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=event)
        )),
    )
    with pytest.raises(LlmTransientError):
        await client.complete(REQUEST)


@pytest.mark.asyncio
async def test_real_sdks_serialize_the_request():
    sent = {}

    def record(name, module):
        def handler(request):
            sent[name] = module.Request("POST", request.url, content=request.read()).content
            return module.Response(400, json={"error": {"type": "invalid_request_error", "message": "stop"}})
        return handler

    claude_client = ClaudeClient("claude-model", "key")
    claude_client._client = anthropic.AsyncAnthropic(
        api_key="key", max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(record("claude", httpx2))),
    )
    gpt_client = OpenAiClient("gpt-model", "key")
    gpt_client._client = openai.AsyncOpenAI(
        api_key="key", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(record("openai", httpx))),
    )

    for client in (claude_client, gpt_client):
        with pytest.raises(LlmRequestError):
            await client.complete(REQUEST)

    assert b'"output_config"' in sent["claude"] and b'"json_schema"' in sent["claude"]
    assert b'"strict":true' in sent["openai"].replace(b" ", b"")
