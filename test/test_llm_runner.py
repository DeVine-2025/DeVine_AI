import asyncio

import pytest

from app.llm import factory
from app.llm.base import LlmCompletion, LlmRequest, LlmUsage
from app.llm.errors import (
    LlmConfigError,
    LlmOutputError,
    LlmRequestError,
    LlmTimeoutError,
    LlmTransientError,
    LlmTruncatedError,
)
from app.llm.json_parser import parse_json_object
from app.llm.runner import LlmRunner

SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}


class FakeClient:
    def __init__(self, model, *outcomes, served=None):
        self.model = model
        self.served = served or model
        self.outcomes = list(outcomes)
        self.calls = 0

    async def complete(self, request):
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, float):
            await asyncio.sleep(outcome)
        return LlmCompletion(outcome, LlmUsage(1, 2), self.served)


def request(attempt=5, total=10):
    return LlmRequest("test", "system", "prompt", SCHEMA, attempt, total)


def runner(*clients, **kwargs):
    return LlmRunner(clients, base_delay=0, **kwargs)


@pytest.mark.asyncio
async def test_transient_error_is_retried_on_same_model():
    primary = FakeClient("p", LlmTransientError(), '{"a": "1"}')
    result = await runner(primary, FakeClient("f", '{"a": "2"}')).generate_json(request())
    assert (result.model, result.data, primary.calls) == ("p", {"a": "1"}, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("error, calls", [
    (LlmRequestError(), 1), (LlmTruncatedError(), 1), (LlmTransientError(), 3),
])
async def test_falls_back_to_next_model(error, calls):
    messages = []
    primary = FakeClient("p", error)
    result = await runner(primary, FakeClient("f", '{"a": "2"}'), notify=messages.append).generate_json(request())
    assert (result.model, primary.calls, len(messages)) == ("f", calls, 1)


@pytest.mark.asyncio
async def test_missing_required_field_is_not_accepted():
    client = FakeClient("p", '{"b": "1"}')
    with pytest.raises(LlmOutputError):
        await runner(client).generate_json(request())
    assert client.calls == 3


@pytest.mark.asyncio
async def test_total_timeout_covers_every_model():
    fallback = FakeClient("f", 5.0)
    started = asyncio.get_running_loop().time()
    with pytest.raises(LlmTimeoutError):
        await runner(FakeClient("p", 5.0), fallback).generate_json(request(attempt=0.1, total=0.15))
    assert asyncio.get_running_loop().time() - started < 1
    assert fallback.calls == 1


@pytest.mark.asyncio
async def test_hanging_model_leaves_time_for_fallback():
    class SlowClient(FakeClient):
        async def complete(self, request):
            await asyncio.sleep(0.3)
            return await super().complete(request)

    result = await runner(FakeClient("p", 5.0), SlowClient("f", '{"a": "2"}')).generate_json(
        request(attempt=0.9, total=1.0)
    )
    assert result.model == "f"


@pytest.mark.asyncio
async def test_slow_model_is_switched_early_but_last_model_is_not_cut():
    started = asyncio.get_running_loop().time()
    result = await runner(FakeClient("p", 5.0), FakeClient("f", '{"a": "2"}'), switch_after=0.1).generate_json(request())
    assert result.model == "f"
    assert asyncio.get_running_loop().time() - started < 1

    class SlowClient(FakeClient):
        async def complete(self, request):
            await asyncio.sleep(0.3)
            return await super().complete(request)

    only = await runner(SlowClient("only", '{"a": "1"}'), switch_after=0.1).generate_json(request())
    assert only.model == "only"


@pytest.mark.asyncio
async def test_reports_model_that_actually_answered(caplog):
    result = await runner(FakeClient("old", '{"a": "1"}', served="new")).generate_json(request())
    assert result.model == "new"
    assert "실제 응답 모델 new" in caplog.text


def test_parse_model_specs():
    assert factory.parse_model_specs("gemini-2.5-flash") == [("gemini", "gemini-2.5-flash")]
    assert factory.parse_model_specs("gemini:g, Claude:c,openai:o") == [
        ("gemini", "g"), ("claude", "c"), ("openai", "o"),
    ]


@pytest.mark.parametrize("value", ["", "claude:", "unknown:model", "claude:claude-opus-5-6"])
def test_invalid_model_setting_fails_early(value, monkeypatch):
    monkeypatch.setattr(factory.settings, "anthropic_api_key", "")
    with pytest.raises(LlmConfigError):
        factory.create_runner(value)


def test_json_parser_repairs_wrapped_json_and_rejects_text():
    assert parse_json_object('```json\n{"a": "1",}\n```') == {"a": "1"}
    with pytest.raises(LlmOutputError):
        parse_json_object("분석할 수 없습니다")
