import subprocess

import pytest

from app.llm.base import LlmResult, LlmUsage
from app.services import analyzer_service as analyzer_module
from app.services.gemini_service import GeminiService
from app.services.orchestration.agents.feature_agent import FeatureAgent
from app.services.orchestration.agents.insight_agent import InsightAgent
from app.services.orchestration.cost_guard import CostGuard
from app.services.orchestration.pipeline import OrchestrationPipeline
from app.services.orchestration.schemas.feature_schema import FEATURE_SCHEMA
from app.services.orchestration.schemas.insight_schema import INSIGHT_SCHEMA
from app.services.orchestration.validators.path_validator import PathValidator
from app.utils.diff_budgeter import budget_commit_messages


def sample(schema, name=""):
    kind = schema["type"]
    if kind == "object":
        return {key: sample(child, key) for key, child in schema["properties"].items()}
    if kind == "array":
        return [sample(schema["items"], name)]
    if kind == "number":
        return 1
    if kind == "boolean":
        return True
    return {"codeLocation": "src/app.py", "keyFiles": ".github/workflows/ci.yml"}.get(name, f"{name} 값")


def assert_contract(value, schema, path="report"):
    if schema["type"] == "object":
        for key in schema["required"]:
            assert key in value, f"{path}.{key} 누락"
            assert_contract(value[key], schema["properties"][key], f"{path}.{key}")
    if schema["type"] == "array":
        assert value, f"{path} 비어 있음"
        for item in value:
            assert_contract(item, schema["items"], path)


class FakeLlm:
    def __init__(self, schema):
        self.schema = schema
        self.request = None

    async def generate_json(self, request):
        self.request = request
        return LlmResult(sample(self.schema), LlmUsage(10, 5), "fake")


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init")
    git("config", "user.name", "tester")
    git("config", "user.email", "tester@example.com")
    for path, text in {
        "src/app.py": "def run():\n    return 1\n",
        ".github/workflows/ci.yml": "name: ci\n",
    }.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "first commit")
    return tmp_path


@pytest.mark.asyncio
async def test_real_repository_produces_report_matching_existing_contract(repo, monkeypatch):
    feature_llm, insight_llm = FakeLlm(FEATURE_SCHEMA), FakeLlm(INSIGHT_SCHEMA)
    pipeline = OrchestrationPipeline(FeatureAgent(feature_llm), InsightAgent(insight_llm), CostGuard("fake", 0.08))
    monkeypatch.setattr(analyzer_module, "create_pipeline", lambda: pipeline)

    report = await analyzer_module.analyzer_service._analyze_contributor(
        str(repo), "https://github.com/test/repo", "tester", "tester@example.com",
        ["PYTHON", "DOCKER"], ["tester@example.com"],
    )

    assert_contract(report, GeminiService.REPORT_SCHEMA)
    assert report["detail"]["infraAndDevOps"]["keyFiles"] == [".github/workflows/ci.yml"]
    assert "PYTHON, DOCKER" in feature_llm.request.prompt
    assert "def run()" in feature_llm.request.prompt
    assert "implemented 값" in insight_llm.request.prompt
    assert "capabilities 값" in insight_llm.request.prompt


def test_path_validator_keeps_dot_directories_and_drops_unknown_infra_files():
    validator = PathValidator({".github/workflows/ci.yml", "src/app.py"})
    result, stats = validator.validate_feature_analysis({
        "codeInsights": [{"codeLocation": ["./src/app.py"]}],
        "infraAndDevOps": {"keyFiles": [".github/workflows/ci.yml", "missing.tf"]},
    })
    assert result["codeInsights"][0]["codeLocation"] == ["src/app.py"]
    assert result["infraAndDevOps"]["keyFiles"] == [".github/workflows/ci.yml"]
    assert stats == {"total_checked": 3, "valid_exact": 2, "corrected": 0, "removed_hallucinations": 1}


def test_commit_messages_are_capped_and_keep_latest_first():
    assert budget_commit_messages(["새 기능", "버그 수정"]) == "새 기능\n버그 수정"
    capped = budget_commit_messages([f"{i} " + "가" * 5000 for i in range(500)])
    assert len(capped) <= 15_000
    assert capped.startswith("0 ")


def test_cost_guard_warns_only_for_known_model_over_budget(caplog):
    assert CostGuard("unknown", 0.01).check(1_000) is None
    assert CostGuard("claude-opus-5-6", 0.01).check(100_000) == pytest.approx(0.30384)
    assert [record.levelname for record in caplog.records if record.levelname == "WARNING"] == ["WARNING"]
