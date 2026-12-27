import subprocess

import pytest

from app.services.analyzer_service import analyzer_service
from app.services.git_service import analyze_contributor_changes, get_rename_history, iter_commit_diffs
from app.services.orchestration.agents.insight_agent import InsightAgent
from app.services.orchestration.pipeline import OrchestrationPipeline
from app.services.orchestration.agents.feature_agent import FeatureAgent
from app.services.orchestration.cost_guard import CostGuard
from app.services.orchestration.schemas.feature_schema import FEATURE_SCHEMA
from app.services.orchestration.schemas.insight_schema import INSIGHT_SCHEMA
from app.services.orchestration.validators.path_validator import PathValidator
from app.services.orchestration.validators.techstack_filter import filter_techstacks
from app.utils.code_outliner import compress_diff_block
from app.utils.diff_budgeter import budget_file_changes_v3
from app.utils.infra_detector import is_infra_file
from app.utils.metadata_extractor import extract_change_metadata
from app.utils.tree_builder import get_all_relative_file_paths
from app.utils.work_summary import current_author_paths, summarize_author_work
from .test_orchestration import FakeLlm


@pytest.fixture
def git_repo(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    def commit(message, files=None, author="tester"):
        for path, text in (files or {}).items():
            target = tmp_path / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        git("add", "-A")
        git("-c", f"user.name={author}", "-c", f"user.email={author}@example.com", "commit", "-m", message)

    git("init")
    return tmp_path, git, commit


def changes_of(path):
    return analyze_contributor_changes(str(path), "tester", "tester@example.com")


def change(added=(), deleted=(), message="작업"):
    return {"date": "2026-01-01", "message": message, "added": list(added), "deleted": list(deleted)}


def file_entry(*changes):
    return {"commits": len(changes), "changes": list(changes)}


def test_callback_style_code_keeps_its_routes_within_limit():
    lines = []
    for i in range(100):
        lines += [f"router.get('/items/{i}', async (req, res) => {{", f"  const row = await service.load(req.params.id, {i});",
                  "  if (!row) {", "    res.status(404).end();", "  }", "  res.json(row);", "});"]
    result = compress_diff_block("routes.js", "\n".join(lines), 6000)
    assert len(result) <= 6000
    assert result.count("router.get") >= 60


def test_yaml_uses_the_remaining_limit_from_both_ends():
    text = "\n".join(f"      - run: ./gradlew :module{i}:build --no-daemon --stacktrace --info -Pprofile=ci" for i in range(100))
    result = compress_diff_block("ci.yml", text, 4500)
    assert 3500 <= len(result) <= 4500
    assert ":module0:" in result and ":module99:" in result


def test_nested_yaml_commands_are_kept():
    text = "\n".join(f"      - name: step {i}\n        run: npm run task-{i} -- --workspace packages/app-{i} --ci --verbose" for i in range(100))
    result = compress_diff_block("ci.yml", text, 4500)
    assert len(result) <= 4500
    assert result.count("run: npm") >= 15


def test_long_lines_do_not_empty_the_block():
    text = "\n".join(f"key{i}: " + "값" * 5000 for i in range(20))
    result = compress_diff_block("data.txt", text, 6000)
    assert 3000 <= len(result) <= 6000


def test_original_implementation_stays_after_many_small_commits():
    body = [f"line {i}" for i in range(265)]
    small = [change([f"fix {i}"], [f"old {i}"]) for i in range(20)]
    business, _, _ = budget_file_changes_v3({"src/app.py": file_entry(*small, change(body, message="최초 구현"))})
    assert "최초 구현" in business
    assert all(line in business for line in body)


def test_original_implementation_stays_when_commits_exceed_the_limit():
    big = [change([f"x{i}_{j} = compute({j})" for j in range(12)], message=f"수정 {i}") for i in range(40)]
    created = change([f"def create_{i}():" for i in range(60)], message="최초 구현")
    business, _, _ = budget_file_changes_v3({"src/app.py": file_entry(*big, created)})
    assert "수정 0" in business and "최초 구현" in business
    assert "def create_59():" in business


def test_every_big_file_keeps_late_methods_when_the_total_is_over_limit():
    def big(name):
        lines = []
        for i in range(12):
            lines += [f"def {name}_{i}():"] + ["    total = total + repository.count()"] * 30
        return file_entry(change(["fix"]), change(lines, message="최초 구현"))

    business, _, truncated = budget_file_changes_v3({f"src/file{n}.py": big(f"job{n}") for n in range(35)})
    assert truncated and len(business) <= 85_000
    assert all(f"def job{n}_11():" in business for n in range(35))


def test_new_files_are_not_a_large_scale_refactoring(git_repo):
    path, _, commit = git_repo
    commit("feat: 기능 추가", {f"src/f{i % 3}/new{i}.py": "a = 1\n" for i in range(40)})
    changes = changes_of(path)
    assert extract_change_metadata(changes["files"], changes["stats"])["is_large_scale_refactoring"] is False


def test_moving_many_files_is_a_large_scale_refactoring(git_repo):
    path, git, commit = git_repo
    commit("feat: 기능 추가", {f"src/old/new{i}.py": f"a = {i}\n" * 5 for i in range(40)})
    git("mv", "src/old", "src/new")
    commit("refactor: 이동")
    changes = changes_of(path)
    meta = extract_change_metadata(changes["files"], changes["stats"])
    assert meta["is_large_scale_refactoring"] is True
    assert "다수 파일 일괄 변경**: 예 (한 커밋에서 수정하거나 이동한 기존 파일 최대 40개)" in meta["summary_text"]


def test_formatting_many_files_is_not_called_refactoring(git_repo):
    path, _, commit = git_repo
    commit("feat: 추가", {f"src/new{i}.py": "def run():\n  return 1\n" for i in range(30)})
    commit("style: 들여쓰기", {f"src/new{i}.py": "def run():\n    return 1\n" for i in range(30)})
    changes = changes_of(path)
    summary = extract_change_metadata(changes["files"], changes["stats"])["summary_text"]
    assert "다수 파일 일괄 변경**: 예" in summary
    assert "리팩토링" not in summary and "구조 변경" not in summary


def test_directory_count_ignores_file_names():
    meta = extract_change_metadata({f"app/module{i}.py": {} for i in range(20)})
    assert meta["directory_distribution"] == {"app": 20}


@pytest.mark.parametrize("valid, raw, expected", [
    ({"index.ts", "src/a/index.ts", "src/b/index.ts"}, "src/payment/index.ts", None),
    ({"main.py", "src/b.py"}, "backend/app/main.py", None),
    ({"app/main.py", "main.py"}, "backend/app/main.py", "app/main.py"),
    ({"index.ts", "src/b/index.ts"}, "b/index.ts", "src/b/index.ts"),
    ({"Button.tsx", "src/b/Button.tsx"}, "b/Button.tsx", "src/b/Button.tsx"),
    ({"index.ts"}, "@/index.ts", "index.ts"),
])
def test_root_files_do_not_confuse_path_correction(valid, raw, expected):
    assert PathValidator(valid, author_paths=valid).validate_and_correct_path(raw) == expected


def test_tracked_files_in_excluded_folder_names_and_korean_names_are_kept(git_repo):
    path, _, commit = git_repo
    commit("feat: 추가", {
        "src/env/loader.py": "a = 1\n", "vendor/custom.py": "a = 1\n", "build/tool.py": "a = 1\n",
        "docs/설계.md": "# 설계\n", "plan b/공백 이름.py": "a = 1\n", "src/logo.svg": "<svg/>\n", "node_modules/x/index.js": "x\n" * 900,
    })
    (path / "untracked.py").write_text("a = 1\n", encoding="utf-8")
    valid = get_all_relative_file_paths(str(path))
    assert {"src/env/loader.py", "vendor/custom.py", "build/tool.py", "docs/설계.md"} <= valid
    assert not {"src/logo.svg", "untracked.py"} & valid

    files = changes_of(path)["files"]
    assert {"docs/설계.md", "plan b/공백 이름.py"} <= files.keys()
    summary = summarize_author_work(files, valid)
    assert "src/env" in summary and "docs" in summary
    assert "node_modules" not in summary


@pytest.mark.parametrize("path, expected", [
    ("src/store/settingsSlice.ts", False),
    ("app/models/user_settings.py", False),
    ("src/configureStore.js", False),
    ("src/aws/S3Uploader.ts", False),
    ("src/features/monitoring/Dashboard.tsx", False),
    ("src/main/java/com/umc/infrastructure/ReportRepositoryImpl.java", False),
    ("webpack.config.js", True),
    ("app/configs/settings.py", True),
    ("src/main/resources/application-config.yml", True),
    ("tsconfig.build.json", True),
    ("scripts/seed.ts", True),
    ("backend/scripts/deploy.sh", True),
    ("backend/k8s/app.yaml", True),
    (".github/actions/setup/index.js", True),
    (".github/ISSUE_TEMPLATE/feature.md", False),
    ("Dockerfile.dev", True),
    ("docker-compose.prod.yml", True),
])
def test_infra_files_are_told_apart_from_features(path, expected):
    assert is_infra_file(path) is expected


def test_moved_files_keep_their_work_amount(git_repo):
    path, git, commit = git_repo
    commit("feat: 다이어리", {"src/pages/Diary.tsx": "".join(f"line {i}\n" for i in range(300))})
    (path / "src/features/diary").mkdir(parents=True)
    git("mv", "src/pages/Diary.tsx", "src/features/diary/Diary.tsx")
    commit("refactor: 이동")
    (path / "src/diary").mkdir()
    git("mv", "src/features/diary/Diary.tsx", "src/diary/DiaryPage.tsx")
    commit("chore: 팀원이 다시 이동", author="mate")

    summary = summarize_author_work(
        changes_of(path)["files"], get_all_relative_file_paths(str(path)), get_rename_history(str(path)))
    assert summary == "- src/diary: +300줄 (DiaryPage.tsx +300)"


def work_summary_of(path):
    return summarize_author_work(
        changes_of(path)["files"], get_all_relative_file_paths(str(path)), get_rename_history(str(path)))


def test_new_file_of_a_teammate_on_the_old_path_is_not_counted_as_mine(git_repo):
    path, git, commit = git_repo
    commit("feat: 추가", {"src/Page.tsx": "".join(f"line {i}\n" for i in range(300))})
    git("mv", "src/Page.tsx", "src/Diary.tsx")
    commit("refactor: 이동", author="mate")
    commit("feat: 새 페이지", {"src/Page.tsx": "mate = 1\n"}, author="mate")
    assert work_summary_of(path) == "- src: +300줄 (Diary.tsx +300)"

    commit("fix: 새 페이지 수정", {"src/Page.tsx": "mate = 1\nmine = 2\n"})
    assert work_summary_of(path) == "- src: +301줄 (Diary.tsx +300, Page.tsx +1)"


def test_file_moved_there_and_back_keeps_its_work(git_repo):
    path, git, commit = git_repo
    commit("feat: 추가", {"src/A.tsx": "".join(f"line {i}\n" for i in range(50))})
    for old, new in (("src/A.tsx", "src/B.tsx"), ("src/B.tsx", "src/A.tsx")):
        git("mv", old, new)
        commit("refactor: 이동")
    assert work_summary_of(path) == "- src: +50줄 (A.tsx +50)"


def test_edit_on_the_old_path_in_another_branch_follows_the_move(git_repo):
    path, git, commit = git_repo
    lines = [f"line {i}\n" for i in range(50)]
    commit("feat: 추가", {"src/A.tsx": "".join(lines)}, author="mate")
    git("branch", "work")
    git("mv", "src/A.tsx", "src/B.tsx")
    commit("refactor: 이동", author="mate")
    git("checkout", "work")
    commit("feat: 옛 경로에서 작업", {"src/A.tsx": "".join(lines) + "mine\n"})
    git("checkout", "-")
    git("-c", "user.name=mate", "-c", "user.email=mate@example.com", "merge", "work", "-m", "merge")
    assert work_summary_of(path) == "- src: +1줄 (B.tsx +1)"


def correct_path(path, raw):
    valid = get_all_relative_file_paths(str(path))
    mine = current_author_paths(changes_of(path)["files"], valid, get_rename_history(str(path)))
    return PathValidator(valid, mine).validate_and_correct_path(raw)


def test_deleted_file_is_not_corrected_to_a_teammates_file(git_repo):
    path, git, commit = git_repo
    commit("feat: 결제 버튼", {"src/payment/Button.tsx": "mine\n"})
    git("rm", "src/payment/Button.tsx")
    commit("refactor: 삭제")
    commit("feat: 관리자 버튼", {"src/admin/Button.tsx": "mate = 1\n" * 20}, author="mate")
    assert correct_path(path, "src/payment/Button.tsx") is None

    git("mv", "src/admin/Button.tsx", "src/Button.tsx")
    commit("refactor: 팀원 파일 이동만")
    assert correct_path(path, "src/payment/Button.tsx") is None


@pytest.mark.parametrize("raw", ["build.sh", "admin/payment/Button.tsx", "payment/Button.tsx"])
def test_file_only_a_teammate_wrote_is_not_my_evidence(git_repo, raw):
    path, _, commit = git_repo
    commit("feat: 추가", {"src/app.py": "a = 1\n"})
    commit("feat: 팀원 작업", {"build.sh": "echo 1\n", "admin/payment/Button.tsx": "mate = 1\n"}, author="mate")
    assert correct_path(path, raw) is None
    assert correct_path(path, "src/app.py") == "src/app.py"

    commit("fix: 팀원 파일 수정", {"build.sh": "echo 2\n", "admin/payment/Button.tsx": "mate = 2\n"})
    assert correct_path(path, raw) in {"build.sh", "admin/payment/Button.tsx"}


def test_my_file_moved_by_a_teammate_is_still_corrected(git_repo):
    path, git, commit = git_repo
    commit("feat: 결제 버튼", {"src/payment/Button.tsx": "mine = 1\n" * 20})
    (path / "src/common").mkdir()
    git("mv", "src/payment/Button.tsx", "src/common/Button.tsx")
    commit("refactor: 이동", author="mate")
    assert correct_path(path, "src/payment/Button.tsx") == "src/common/Button.tsx"


@pytest.mark.asyncio
@pytest.mark.parametrize("large, label", [(False, "아니요"), (True, "예")])
async def test_second_stage_gets_evidence_and_code_computed_scale(large, label):
    feature_llm, insight_llm = FakeLlm(FEATURE_SCHEMA), FakeLlm(INSIGHT_SCHEMA)
    pipeline = OrchestrationPipeline(FeatureAgent(feature_llm), InsightAgent(insight_llm), CostGuard("fake", 0.08))
    result = await pipeline.execute(
        repo_url="https://github.com/test/repo", author_name="tester", total_commits=1, user_commits=1,
        contribution_ratio=100, tech_stack='{"frameworks": ["FastAPI"]}', tree_structure="", valid_paths={"src/app.py"},
        author_paths={"src/app.py"},
        lines_added=1, lines_deleted=0, files_modified=77, commit_messages="", file_changes="", other_contributors="",
        total_files=1, total_lines=1, development_period="", is_large_scale=large,
    )
    prompt = insight_llm.request.prompt
    assert "FastAPI" in prompt
    assert "title 값: points 값 (위치: src/app.py)" in prompt
    assert "- src: 1개" in prompt
    assert "총 수정 파일: 77개" in prompt
    assert f"다수 파일 일괄 변경: {label}\n" in prompt
    assert "대규모 리팩토링" not in prompt and "large-scale" not in prompt
    meta = result.report["detail"]["migrationMeta"]
    assert (meta["totalFilesModified"], meta["isLargeScale"]) == (77, large)


@pytest.mark.parametrize("names, available, expected", [
    (["FRONTEND", "REACT", "ZUSTAND", "INFRA", "REACT"], ["FRONTEND", "INFRA", "REACT", "NEXTJS"], ["REACT"]),
    (["BACKEND", "JAVA"], None, ["JAVA"]),
    ([], ["JAVA"], []),
])
def test_techstacks_keep_only_selectable_technologies(names, available, expected):
    assert filter_techstacks(names, available) == expected


def test_busy_author_keeps_late_methods_of_a_big_commit(git_repo):
    path, _, commit = git_repo
    commit("feat: 화면 추가", {f"src/page{i}.py": f"a = {i}\n" for i in range(110)})
    commit("feat: 서비스 추가", {
        "src/service.py": "".join(f"def job_{i}():\n" + "    total = total + 1\n" * 9 for i in range(30)),
    })
    context = analyzer_service._extract_analysis_context_sync(
        str(path), "https://github.com/test/repo", "tester", "tester@example.com")
    assert "def job_29():" in context["file_changes"]


def test_declarations_come_before_annotations_and_deleted_code():
    lines = ["+추가:"]
    for i in range(40):
        lines += ["    @Getter", "    @NoArgsConstructor(access = AccessLevel.PROTECTED)", f'    @GetMapping("/items/{i}")',
                  f"    public ItemResponse findItem{i}(Long id) {{", "        return service.find(id);", "    }"]
    lines += ["-삭제:"] + [f"    public ItemResponse oldItem{i}(Long id) {{" for i in range(40)]
    result = compress_diff_block("ItemController.java", "\n".join(lines), 3000)
    assert len(result) <= 3000
    assert all(f"findItem{i}(" in result for i in range(40))


def test_unused_infra_budget_goes_to_feature_code():
    files = {f"src/file{n}.py": file_entry(change([f"value_{n}_{i} = compute({i})" for i in range(200)])) for n in range(30)}
    small, _, _ = budget_file_changes_v3(files, max_business_chars=30_000, max_infra_chars=0)
    large, _, _ = budget_file_changes_v3(files, max_business_chars=30_000, max_infra_chars=20_000)
    assert len(small) <= 30_000 < len(large) <= 50_000


def test_unreadable_commit_is_reported_instead_of_ignored(git_repo):
    path, _, commit = git_repo
    commit("feat: 추가", {"a.py": "a = 1\n"})
    with pytest.raises(RuntimeError):
        list(iter_commit_diffs(str(path), ["0" * 40]))
