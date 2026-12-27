import asyncio
import json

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
from app.llm.schema_check import find_schema_error
from app.services.orchestration.agents.feature_agent import FeatureAgent
from app.services.orchestration.agents.insight_agent import InsightAgent
from app.services.orchestration.schemas.feature_schema import FEATURE_SCHEMA
from app.services.orchestration.schemas.insight_schema import INSIGHT_SCHEMA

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


def sample(schema):
    if schema["type"] == "object":
        return {key: sample(value) for key, value in schema["properties"].items()}
    if schema["type"] == "array":
        return [sample(schema["items"])]
    return {"string": "값", "number": 1, "boolean": True}[schema["type"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("schema", [FEATURE_SCHEMA, INSIGHT_SCHEMA])
async def test_malformed_answer_is_switched_to_next_model(schema):
    bad = FakeClient("p", json.dumps({key: None for key in schema["required"]}))
    good = FakeClient("f", json.dumps(sample(schema)))
    req = LlmRequest("test", "system", "prompt", schema, 5, 10)
    result = await runner(bad, good).generate_json(req)
    assert (result.model, result.data) == ("f", sample(schema))
    with pytest.raises(LlmOutputError):
        await runner(bad, bad).generate_json(req)


@pytest.mark.parametrize("value, path", [
    ({"items": [{"n": 1}]}, None),
    ({"items": []}, None),
    ({"items": [{"n": 1.5, "extra": None}]}, None),
    ([], "응답"),
    ({}, "items"),
    ({"items": "a"}, "items"),
    ({"items": [{"n": 1}, {}]}, "items[1].n"),
    ({"items": [{"n": True}]}, "items[0].n"),
    ({"items": [{"n": "1"}]}, "items[0].n"),
])
def test_schema_error_points_to_the_broken_field(value, path):
    schema = {"type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": {
        "type": "object", "required": ["n"], "properties": {"n": {"type": "number"}}}}}}
    error = find_schema_error(value, schema)
    assert error is None if path is None else error.startswith(f"{path} ")


def empty(schema):
    if schema["type"] == "object":
        return {key: empty(value) for key, value in schema["properties"].items()}
    return {"array": [], "string": " ", "number": 0, "boolean": False}[schema["type"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("schema, has_content, key", [
    (FEATURE_SCHEMA, FeatureAgent.has_content, "implementedFeatures"),
    (FEATURE_SCHEMA, FeatureAgent.has_content, "infraAndDevOps"),
    (INSIGHT_SCHEMA, InsightAgent.has_content, "overview"),
])
async def test_blank_answer_is_switched_to_next_model(schema, has_content, key):
    blank = FakeClient("p", json.dumps(empty(schema)))
    req = LlmRequest("test", "system", "prompt", schema, 5, 10, has_content=has_content)
    result = await runner(blank, FakeClient("f", json.dumps(sample(schema)))).generate_json(req)
    assert result.model == "f"
    with pytest.raises(LlmOutputError):
        await runner(blank, blank).generate_json(req)

    partly_blank = {**empty(schema), key: sample(schema)[key]}
    result = await runner(FakeClient("p", json.dumps(partly_blank))).generate_json(req)
    assert result.data == partly_blank


@pytest.mark.parametrize("infra, expected", [
    ({"hasInfraWork": False, "technologies": [], "summary": "No infrastructure changes", "keyFiles": []}, False),
    ({"hasInfraWork": True, "technologies": [], "summary": " ", "keyFiles": []}, False),
    ({"hasInfraWork": True, "technologies": ["Docker"], "summary": "", "keyFiles": []}, True),
])
def test_infra_counts_as_content_only_when_there_is_work(infra, expected):
    assert FeatureAgent.has_content({**empty(FEATURE_SCHEMA), "infraAndDevOps": infra}) is expected


def test_insight_without_summary_is_not_content():
    data = {**empty(INSIGHT_SCHEMA), "projectOverview": sample(INSIGHT_SCHEMA)["projectOverview"]}
    assert not InsightAgent.has_content(data)
    assert InsightAgent.has_content(sample(INSIGHT_SCHEMA))


@pytest.mark.asyncio
@pytest.mark.parametrize("secret", ['password="MARKERx9x9x9"', 'password="MARKERabcdef', "token=MARKERx9x9x9"])
async def test_every_model_receives_masked_prompt(secret):
    prompts = []

    class RecordingClient(FakeClient):
        async def complete(self, request):
            prompts.append(request.prompt)
            return await super().complete(request)

    req = LlmRequest("test", "system", f"앞 내용\n{secret}\n뒤 내용", SCHEMA, 5, 10)
    await runner(RecordingClient("p", "{}"), RecordingClient("f", '{"a": "b"}')).generate_json(req)
    assert len(prompts) > 1
    assert all("MARKER" not in prompt and prompt.endswith("\n뒤 내용") for prompt in prompts)
