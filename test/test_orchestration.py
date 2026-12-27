import subprocess

import pytest

from app.llm.base import LlmResult, LlmUsage
from app.services import analyzer_service as analyzer_module
from app.services.orchestration.agents.feature_agent import FeatureAgent
from app.services.orchestration.agents.insight_agent import InsightAgent
from app.services.orchestration.cost_guard import CostGuard
from app.services.orchestration.pipeline import OrchestrationPipeline
from app.services.orchestration.schemas.feature_schema import FEATURE_SCHEMA
from app.services.orchestration.schemas.insight_schema import INSIGHT_SCHEMA
from app.services.orchestration.validators.path_validator import PathValidator
from app.utils.code_outliner import compress_diff_block, is_signature_line
from app.utils.diff_budgeter import budget_commit_messages
from app.services.git_service import get_all_contributors_summary
from app.utils.work_summary import summarize_author_work, summarize_other_contributors
from .report_contract import REPORT_SCHEMA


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
    return {"techstacks": "PYTHON", "codeLocation": "src/app.py", "keyFiles": ".github/workflows/ci.yml"}.get(name, f"{name} 값")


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

    assert_contract(report, REPORT_SCHEMA)
    assert report["detail"]["infraAndDevOps"]["keyFiles"] == [".github/workflows/ci.yml"]
    assert "PYTHON, DOCKER" in feature_llm.request.prompt
    assert "=== .github/workflows/ci.yml (" in feature_llm.request.prompt
    assert "def run()" in feature_llm.request.prompt
    assert "- src: +2줄 (app.py +2)" in feature_llm.request.prompt
    assert "(다른 기여자 없음)" in feature_llm.request.prompt
    assert "implemented 값" in insight_llm.request.prompt
    assert "capabilities 값" in insight_llm.request.prompt


def test_path_validator_keeps_dot_directories_and_drops_unknown_infra_files():
    paths = {".github/workflows/ci.yml", "src/app.py"}
    validator = PathValidator(paths, author_paths=paths)
    result, stats = validator.validate_feature_analysis({
        "codeInsights": [{"codeLocation": ["./src/app.py"]}],
        "infraAndDevOps": {"keyFiles": [".github/workflows/ci.yml", "missing.tf"]},
    })
    assert result["codeInsights"][0]["codeLocation"] == ["src/app.py"]
    assert result["infraAndDevOps"]["keyFiles"] == [".github/workflows/ci.yml"]
    assert stats == {"total_checked": 3, "valid_exact": 2, "corrected": 0, "removed_hallucinations": 1, "removed_claims": 0}


@pytest.mark.parametrize("raw, expected", [
    ("src/pages/Login.tsx", "src/pages/Login.tsx"),
    ("@/pages/Login.tsx", "src/pages/Login.tsx"),
    ("repo/src/pages/Login.tsx", "src/pages/Login.tsx"),
    ("src/old/Login.tsx", "src/pages/Login.tsx"),
    ("b/index.ts", "src/b/index.ts"),
    ("lib/payment/index.ts", None),
    ("lib/main.py", None),
    ("lib/Card.tsx", None),
    ("src/pay/Pay.tsx", None),
])
def test_path_is_corrected_only_when_the_match_is_clear(raw, expected):
    validator = PathValidator({
        "src/a/index.ts", "src/b/index.ts", "src/main.py", "src/pages/Login.tsx", "src/x/Card.tsx", "src/y/Card.tsx",
    }, author_paths={"src/pages/Login.tsx", "src/b/index.ts", "src/x/Card.tsx"})
    assert validator.validate_and_correct_path(raw) == expected


def test_feature_without_valid_path_stays_empty():
    result, _ = PathValidator({"src/app.py"}, author_paths={"src/app.py"}).validate_feature_analysis({
        "implementedFeatures": [{"features": [{"codeLocation": ["src/pay.py"]}]}],
    })
    assert result["implementedFeatures"][0]["features"][0]["codeLocation"] == []


@pytest.mark.parametrize("line, expected", [
    ("    public ResponseEntity<ReportRes> createReport(Long id) {", True),
    ("    private void validateOwner(Member m) {", True),
    ("    public Map<String, List<Long>> group(", True),
    ("    Optional<Report> findById(Long id);", True),
    ("public static final class Holder {", True),
    ("pub fn install(app: &App) -> Result<()> {", True),
    ("pub(crate) struct Manifest {", True),
    ("impl Manager for App {", True),
    ("    override suspend fun load() {", True),
    ("  async handleSubmit(e) {", True),
    ("  render() {", True),
    ("    if (report.isEmpty()) {", False),
    ("    } else if (ready) {", False),
    ("    return repository.save(report);", False),
    ("    private final Clock clock = Clock.systemUTC();", False),
    ("    reportRepository.save(report);", False),
    ("    items.forEach((item) => {", False),
    ("router.get('/items/:id', async (req, res) => {", True),
    ("    const value = cache.get('key');", False),
])
def test_signature_lines(line, expected):
    assert is_signature_line(line) is expected


def test_big_file_keeps_every_method_name_within_limit():
    body = "\n".join("        total = total + repository.count();" for _ in range(20))
    code = "\n".join(f"    public Response<Item> handle{i}(Long id) {{\n{body}\n    }}" for i in range(60))
    result = compress_diff_block("Big.java", code, 6000)
    assert len(result) <= 6000
    assert all(f"handle{i}(" in result for i in range(60))


def test_other_contributors_include_their_folders_and_commits(repo):
    def commit(message):
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "-c", "user.name=mate", "-c", "user.email=mate@example.com", "commit", "-m", message],
            cwd=repo, check=True, capture_output=True,
        )

    (repo / "src/old").mkdir()
    (repo / "src/old/calendar.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    (repo / "package-lock.json").write_text("{}\n" * 50, encoding="utf-8")
    commit("feat: 캘린더 추가 | 월간 보기")
    (repo / "src/old").rename(repo / "src/calendar")
    commit("chore: 폴더 이동")

    contributors = get_all_contributors_summary(str(repo), exclude_author="tester")
    assert list(contributors) == ["mate"]
    assert contributors["mate"]["commits"] == 2
    assert "package-lock.json" not in contributors["mate"]["files"]

    summary = summarize_other_contributors(contributors)
    assert "- mate: 2커밋" in summary
    assert "커밋: feat: 캘린더 추가 | 월간 보기 / chore: 폴더 이동" in summary


def test_author_work_lists_biggest_existing_areas_first():
    def change(added):
        return {"changes": [{"commit": "c1", "addedCount": added}]}

    summary = summarize_author_work(
        {
            "src/diary/Detail.tsx": change(358), "src/diary/Write.tsx": change(227), "src/login/Login.tsx": change(30),
            "src/removed/Old.tsx": change(900), "package.json": change(700), "src/diary/Detail.stories.tsx": change(500),
        },
        {"src/diary/Detail.tsx", "src/diary/Write.tsx", "src/login/Login.tsx", "package.json", "src/diary/Detail.stories.tsx"},
    )
    assert summary.splitlines() == [
        "- src/diary: +585줄 (Detail.tsx +358, Write.tsx +227)",
        "- src/login: +30줄 (Login.tsx +30)",
    ]


def test_commit_messages_are_capped_and_keep_latest_first():
    assert budget_commit_messages(["새 기능", "버그 수정"]) == "새 기능\n버그 수정"
    capped = budget_commit_messages([f"{i} " + "가" * 5000 for i in range(500)])
    assert len(capped) <= 15_000
    assert capped.startswith("0 ")


def test_cost_guard_warns_only_for_known_model_over_budget(caplog):
    assert CostGuard("unknown", 0.01).check(1_000) is None
    assert CostGuard("claude-opus-5-6", 0.01).check(100_000) == pytest.approx(0.30384)
    assert [record.levelname for record in caplog.records if record.levelname == "WARNING"] == ["WARNING"]
