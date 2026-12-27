import json
import subprocess
import time

import pytest

from app.errors.exceptions import AnalysisException, NoContributionException
from app.llm.base import LlmResult, LlmUsage
from app.llm.runner import LlmRunner
from app.services import analyzer_service as analyzer_module
from app.services.analyzer_service import analyzer_service
from app.services.git_service import (
    MAX_STORED_DIFF_CHARS,
    analyze_contributor_changes,
    get_all_contributors_summary,
    get_rename_history,
    iter_commit_diffs,
)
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
from app.utils.secret_filter import SECRET_MASK, mask_secrets
from app.utils.tree_builder import get_all_relative_file_paths
from app.utils.work_summary import current_author_paths, summarize_author_work
from .test_llm_runner import FakeClient
from .test_orchestration import FakeLlm, sample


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
    assert "다수 파일 일괄 변경**: 예 (한 커밋에서 수정, 이동, 삭제한 기존 파일 최대 40개)" in meta["summary_text"]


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


@pytest.mark.parametrize("name, email, mine", [
    ("tester", "other@example.com", False),
    ("tester", "123+mate@users.noreply.github.com", False),
    ("별명", "Tester@Example.com", True),
    ("별명", "second@example.com", True),
    ("별명", "123+tester@users.noreply.github.com", True),
    ("tester2", "tester2@example.com", False),
    ("별명", "mytester@example.com", False),
    ("별명", "123+tester2@users.noreply.github.com", False),
])
def test_only_exact_author_matches_are_mine(git_repo, name, email, mine):
    path, git, commit = git_repo
    commit("feat: 내 작업", {"mine.py": "a = 1\n"})
    (path / "other.py").write_text("b = 1\n", encoding="utf-8")
    git("add", "-A")
    git("-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "-m", "feat: 다른 작업")
    emails = ["tester@example.com", "second@example.com"]
    changes = analyze_contributor_changes(str(path), "tester", emails[0], emails)
    assert changes["stats"]["totalCommits"] == changes["stats"]["totalAdded"] == (2 if mine else 1)
    assert ("other.py" in changes["files"]) is mine
    others = get_all_contributors_summary(str(path), exclude_author="tester", exclude_emails=emails)
    assert list(others) == ([] if mine else [name])


def test_name_is_used_only_without_emails(git_repo):
    path, _, commit = git_repo
    commit("feat: 내 작업", {"mine.py": "a = 1\n"})
    commit("feat: 팀원 작업", {"other.py": "a = 1\n"}, author="tester2")
    assert set(analyze_contributor_changes(str(path), "tester")["files"]) == {"mine.py"}


def author_paths_of(path):
    return current_author_paths(
        changes_of(path)["files"], get_all_relative_file_paths(str(path)), get_rename_history(str(path)))


def test_file_recreated_by_a_teammate_is_not_mine(git_repo):
    path, git, commit = git_repo
    commit("feat: 추가", {"src/A.py": "a = 1\nb = 2\n", "src/keep.py": "k = 1\n"})
    git("rm", "-q", "src/A.py")
    commit("refactor: 삭제", author="mate")
    commit("feat: 새 파일", {"src/A.py": "class Mate:\n    pass\n"}, author="mate")
    assert correct_path(path, "src/A.py") is None
    assert "A.py" not in work_summary_of(path)
    assert changes_of(path)["stats"]["totalAdded"] == 3

    commit("feat: 새 파일에 작업", {"src/A.py": "class Mate:\n    pass\nmine = 1\n"})
    assert correct_path(path, "src/A.py") == "src/A.py"
    assert "A.py +1" in work_summary_of(path)


def test_file_i_deleted_and_a_teammate_recreated_is_not_mine(git_repo):
    path, git, commit = git_repo
    commit("feat: 추가", {"src/A.py": "a = 1\n"})
    git("rm", "-q", "src/A.py")
    commit("refactor: 삭제")
    commit("feat: 새 파일", {"src/A.py": "class Mate:\n    pass\n"}, author="mate")
    assert author_paths_of(path) == set()


def test_moved_file_recreated_by_a_teammate_is_not_mine(git_repo):
    path, git, commit = git_repo
    commit("feat: 추가", {"src/A.py": "a = 1\n" * 20})
    git("mv", "src/A.py", "src/B.py")
    commit("refactor: 이동", author="mate")
    git("rm", "-q", "src/B.py")
    commit("refactor: 삭제", author="mate")
    commit("feat: 새 파일", {"src/B.py": "class Mate:\n    pass\n"}, author="mate")
    assert author_paths_of(path) == set()


def test_deleted_file_does_not_follow_an_older_move_of_the_same_path(git_repo):
    path, git, commit = git_repo
    commit("feat: 추가", {"src/A.py": "mate = 1\n" * 20}, author="mate")
    git("mv", "src/A.py", "src/B.py")
    commit("refactor: 이동", author="mate")
    commit("feat: 추가", {"src/A.py": "mine = 1\n"})
    git("rm", "-q", "src/A.py")
    commit("refactor: 삭제", author="mate")
    assert author_paths_of(path) == set()


def test_restored_file_is_still_mine(git_repo):
    path, git, commit = git_repo
    commit("feat: 추가", {"src/A.py": "a = 1\n"})
    git("rm", "-q", "src/A.py")
    commit("refactor: 삭제", author="mate")
    commit("revert: 되돌리기", {"src/A.py": "a = 1\n"}, author="mate")
    assert author_paths_of(path) == {"src/A.py"}


def test_teammates_file_i_deleted_is_not_mine_after_restore(git_repo):
    path, git, commit = git_repo
    commit("feat: 추가", {"src/A.py": "a = 1\n"}, author="mate")
    git("rm", "-q", "src/A.py")
    commit("refactor: 삭제")
    commit("revert: 되돌리기", {"src/A.py": "a = 1\n"}, author="mate")
    assert author_paths_of(path) == set()


def test_file_kept_in_a_merge_despite_deletion_is_still_mine(git_repo):
    path, git, commit = git_repo
    commit("feat: 추가", {"src/A.py": "a = 1\n", "other.py": "a = 1\n"}, author="mate")
    git("branch", "work")
    git("rm", "-q", "src/A.py")
    commit("refactor: 삭제", author="mate")
    git("checkout", "-q", "work")
    commit("feat: 작업", {"src/A.py": "a = 1\nmine = 1\n"})
    git("checkout", "-q", "-")
    subprocess.run(
        ["git", "-c", "user.name=tester", "-c", "user.email=tester@example.com", "merge", "work"],
        cwd=path, capture_output=True)
    commit("merge: 파일 유지")
    assert (path / "src/A.py").exists()
    assert author_paths_of(path) == {"src/A.py"}


def test_late_code_of_a_long_file_is_kept(git_repo):
    path, _, commit = git_repo
    commit("feat: 추가", {"large.py": "x\n" * 1001 + "def late(): pass\n"})
    changes = changes_of(path)
    assert changes["stats"]["totalAdded"] == 1002
    assert "def late" in budget_file_changes_v3(changes["files"])[0]


def test_huge_file_keeps_late_declarations_within_the_stored_limit(git_repo):
    path, _, commit = git_repo
    body = "".join(f"value_{i} = compute({i})\n" for i in range(20_000))
    commit("feat: 추가", {"huge.py": body + "def late(): pass\n" + body})
    changes = changes_of(path)
    entry = changes["files"]["huge.py"]["changes"][0]
    assert entry["addedCount"] == 40_001
    assert sum(map(len, entry["added"])) <= MAX_STORED_DIFF_CHARS
    business, _, _ = budget_file_changes_v3(changes["files"])
    assert "def late" in business and len(business) <= 6100


def test_adding_lines_to_many_existing_files_is_a_bulk_change(git_repo):
    path, _, commit = git_repo
    commit("feat: 추가", {f"src/f{i}.py": "a = 1\n" for i in range(30)}, author="mate")
    commit("feat: 줄 추가", {f"src/f{i}.py": "a = 1\nb = 2\n" for i in range(30)})
    changes = changes_of(path)
    assert changes["stats"]["maxRestructuredFiles"] == 30
    assert extract_change_metadata(changes["files"], changes["stats"])["is_large_scale_refactoring"]


def test_lock_files_are_neither_evidence_nor_work(git_repo):
    path, _, commit = git_repo
    kept = {"package.json", "src/MemberBlock.java", "src/한글 파일.py", "src/env/a.py", "vendor/b.py", "build/c.py"}
    locks = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "web/package-lock.json", "web/pnpm-lock.yaml", "src/logo.png"}
    commit("feat: 추가", {name: "a\n" for name in kept | locks})
    assert get_all_relative_file_paths(str(path)) == kept
    assert set(changes_of(path)["files"]) == kept


class AnswerLlm:
    def __init__(self, answer):
        self.answer = answer
        self.request = None

    async def generate_json(self, request):
        self.request = request
        return LlmResult(self.answer, LlmUsage(10, 5), "fake")


async def report_of(path, monkeypatch, feature_llm, insight_llm=None):
    pipeline = OrchestrationPipeline(
        FeatureAgent(feature_llm), InsightAgent(insight_llm or FakeLlm(INSIGHT_SCHEMA)), CostGuard("fake", 0.08))
    monkeypatch.setattr(analyzer_module, "create_pipeline", lambda: pipeline)
    return await analyzer_service._analyze_contributor(
        str(path), "https://github.com/test/repo", "tester", "tester@example.com",
        ["PYTHON", "DOCKER"], ["tester@example.com"])


def feature(name, *paths):
    return {"name": name, "implementation": ["구현"], "codeLocation": list(paths), "details": ["세부"]}


def feature_answer(features, infra_files=("ci/none.yml",)):
    answer = sample(FEATURE_SCHEMA)
    answer["techstacks"] = ["PYTHON", "DOCKER"]
    answer["implementedFeatures"] = [{"category": "분류", "categoryNumber": 1, "features": features}]
    answer["codeInsights"] = []
    answer["keyImplementations"] = [
        {"title": f"{item['name']} 연동", "description": "설명", "capabilities": ["역량"]} for item in features
    ]
    answer["projectSummary"] = {
        "implemented": [f"{item['name']} 작업 완료" for item in features],
        "notImplemented": [],
    }
    answer["infraAndDevOps"] = {
        "hasInfraWork": True, "technologies": ["Actions"], "summary": "배포 자동화", "keyFiles": list(infra_files)}
    return answer


@pytest.mark.asyncio
async def test_claims_backed_only_by_teammates_files_are_removed(git_repo, monkeypatch):
    path, git, commit = git_repo
    commit("feat: 팀원 작업", {"src/pay.py": "a = 1\n", ".github/workflows/ci.yml": "on: push\n"}, author="mate")
    commit("feat: 내 작업", {"src/login.py": "a = 1\n", "src/old.py": "b = 1\n"})
    git("rm", "-q", "src/old.py")
    commit("refactor: 삭제")
    commit("feat: 새 파일", {"src/old.py": "class Mate:\n    pass\n"}, author="mate")
    insight = FakeLlm(INSIGHT_SCHEMA)
    report = await report_of(path, monkeypatch, AnswerLlm(feature_answer([
        feature("팀원 결제", "src/pay.py"),
        feature("내 로그인", "src/login.py", "src/pay.py"),
        feature("지워진 내 기능", "src/old.py"),
        feature("없는 경로 기능", "src/unknown/none.py"),
    ], infra_files=[".github/workflows/ci.yml"])), insight)

    detail = report["detail"]
    kept = detail["implementedFeatures"][0]["features"]
    assert [(item["name"], item["codeLocation"]) for item in kept] == [
        ("내 로그인", ["src/login.py"]), ("지워진 내 기능", []), ("없는 경로 기능", [])]
    assert detail["infraAndDevOps"] == {"hasInfraWork": False, "technologies": [], "summary": "", "keyFiles": []}
    assert report["techstacks"] == ["PYTHON"]
    assert "팀원 결제" not in str(report) and "팀원 결제" not in insight.request.prompt
    assert "배포 자동화" not in insight.request.prompt
    assert detail["projectSummary"]["implemented"] == ["내 로그인", "지워진 내 기능"]
    assert report["main"]["keyImplementations"][0] == {
        "title": "내 로그인", "description": "구현", "capabilities": ["분류"]}


@pytest.mark.parametrize("paths, kept", [
    (["src/pay.py"], False),
    (["src/pay.py", "src/fake.py"], False),
    (["src/fake.py", "src/pay.py", "src/none.py"], False),
    (["src/pay.py", "src/login.py"], True),
    (["src/pay.py", "src/deleted.py"], True),
    (["src/pay.py", "lib/Card.py"], True),
    (["src/fake.py"], True),
    ([], True),
])
def test_unknown_paths_do_not_protect_a_teammates_claim(paths, kept):
    validator = PathValidator(
        {"src/pay.py", "src/login.py", "src/a/Card.py", "src/b/Card.py"},
        author_paths={"src/login.py", "src/a/Card.py"},
        touched_paths={"src/login.py", "src/a/Card.py", "src/deleted.py"})
    result, _ = validator.validate_feature_analysis(feature_answer([feature("기능", *paths)], infra_files=paths))
    assert bool(result["implementedFeatures"]) is kept
    assert result["infraAndDevOps"]["hasInfraWork"] is kept


@pytest.mark.asyncio
async def test_own_infra_work_is_kept(git_repo, monkeypatch):
    path, _, commit = git_repo
    commit("ci: 추가", {"Dockerfile": "FROM python\n", "src/login.py": "a = 1\n"})
    report = await report_of(path, monkeypatch, AnswerLlm(feature_answer([feature("로그인", "src/login.py")])))
    assert report["detail"]["infraAndDevOps"]["summary"] == "배포 자동화"
    assert report["techstacks"] == ["PYTHON", "DOCKER"]
    assert report["detail"]["projectSummary"]["implemented"] == ["로그인 작업 완료"]


@pytest.mark.asyncio
async def test_infra_only_contribution_makes_a_report(git_repo, monkeypatch):
    path, _, commit = git_repo
    commit("ci: 추가", {"Dockerfile": "FROM python\n"})
    answer = feature_answer([], infra_files=["Dockerfile"])
    answer["implementedFeatures"] = []
    client = FakeClient("p", json.dumps(answer))
    report = await report_of(path, monkeypatch, LlmRunner([client], base_delay=0))
    assert client.calls == 1
    assert report["detail"]["infraAndDevOps"]["keyFiles"] == ["Dockerfile"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key_implementations, made", [
    ([], False),
    ([{"title": "로그인", "description": "구현", "capabilities": []}], True),
])
async def test_report_needs_own_work_after_infra_is_dropped(git_repo, monkeypatch, key_implementations, made):
    path, _, commit = git_repo
    commit("feat: 내 작업", {"src/login.py": "a = 1\n"})
    answer = feature_answer([], infra_files=["Dockerfile"])
    answer["implementedFeatures"] = []
    answer["keyImplementations"] = key_implementations
    insight = FakeLlm(INSIGHT_SCHEMA)
    if made:
        report = await report_of(path, monkeypatch, AnswerLlm(answer), insight)
        assert report["main"]["keyImplementations"] == key_implementations
    else:
        with pytest.raises(AnalysisException):
            await report_of(path, monkeypatch, AnswerLlm(answer), insight)
    assert (insight.request is not None) is made


def test_git_failure_is_not_reported_as_no_contribution(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "none"))
    with pytest.raises(RuntimeError, match="커밋 목록"):
        changes_of(tmp_path)


@pytest.mark.asyncio
async def test_report_fails_when_every_claim_is_a_teammates(git_repo, monkeypatch):
    path, _, commit = git_repo
    commit("feat: 팀원 작업", {"src/pay.py": "a = 1\n"}, author="mate")
    commit("feat: 내 작업", {"src/login.py": "a = 1\n"})
    with pytest.raises(AnalysisException):
        await report_of(path, monkeypatch, AnswerLlm(feature_answer([feature("팀원 결제", "src/pay.py")])))


@pytest.mark.asyncio
@pytest.mark.parametrize("mine", [{}, {"logo.png": "x", "yarn.lock": "x"}])
async def test_no_own_code_fails_before_calling_a_model(git_repo, monkeypatch, mine):
    path, _, commit = git_repo
    commit("feat: 팀원 작업", {"src/pay.py": "a = 1\n"}, author="mate")
    if mine:
        commit("chore: 이미지", mine)
    llm = FakeLlm(FEATURE_SCHEMA)
    with pytest.raises(NoContributionException):
        await report_of(path, monkeypatch, llm)
    assert llm.request is None


def test_lines_that_look_like_diff_headers_are_counted(git_repo):
    path, _, commit = git_repo
    commit("feat: 추가", {"a.js": "let count = 0;\n", "b.sql": "-- 설명\nselect 1;\n"}, author="mate")
    commit("feat: 수정", {"a.js": "let count = 0;\n++count;\n", "b.sql": "select 1;\n"})
    changes = changes_of(path)
    assert (changes["stats"]["totalAdded"], changes["stats"]["totalDeleted"]) == (1, 1)
    assert changes["files"]["a.js"]["changes"][0]["added"] == ["++count;"]
    assert changes["files"]["b.sql"]["changes"][0]["deleted"] == ["-- 설명"]


@pytest.mark.parametrize("sizes, limit", [
    ([2000] * 20 + [70] * 15, 60_000),
    ([2000] + [70] * 34, 13_000),
    ([400] * 35, 6_000),
])
def test_diff_stays_within_the_total_limit(sizes, limit):
    files = {f"src/file{i}.py": file_entry(change(["a=0"] * size + [f"def late{i}(): pass"])) for i, size in enumerate(sizes)}
    business, _, truncated = budget_file_changes_v3(files, max_business_chars=limit, max_infra_chars=0)
    assert limit * 0.8 <= len(business) <= limit
    assert truncated
    assert business.count("=== src/file") == business.count("def late") == 35


@pytest.mark.parametrize("files, truncated", [
    ({f"src/f{i}.py": file_entry(change(["a"])) for i in range(35)}, False),
    ({f"src/f{i}.py": file_entry(change(["a"])) for i in range(36)}, True),
    ({"a.py": file_entry(change(["a = 0"] * 2000))}, True),
    ({"a.py": file_entry(*[change(["a = 0"] * 150)] * 9)}, True),
])
def test_truncated_flag_covers_files_commits_and_bodies(files, truncated):
    assert budget_file_changes_v3(files)[2] is truncated


@pytest.mark.asyncio
@pytest.mark.parametrize("mine, key_files, has_docker", [
    ({"src/login.py": "a = 1\n"}, ["Dockerfile"], False),
    ({"src/login.py": "a = 1\n"}, ["src/login.py"], False),
    ({"src/login.py": "a = 1\n", "package.json": "{}\n"}, ["Dockerfile"], False),
    ({"src/login.py": "a = 1\n", "package.json": "{}\n"}, ["package.json"], False),
    ({"src/login.py": "a = 1\n", "README.md": "docker compose up\n"}, [], False),
    ({"api/Dockerfile": "FROM python\n"}, ["api/Dockerfile"], True),
    ({"compose.yaml": "services: {}\n"}, ["compose.yaml"], True),
    ({".github/workflows/ci.yml": "run: docker build .\n"}, [".github/workflows/ci.yml"], True),
    ({"src/runner.py": "import docker\n"}, [], True),
])
async def test_docker_needs_evidence_in_own_changes(git_repo, monkeypatch, mine, key_files, has_docker):
    path, _, commit = git_repo
    commit("ci: 팀원 작업", {"Dockerfile": "FROM node\n"}, author="mate")
    commit("feat: 내 작업", mine)
    answer = feature_answer([feature("내 작업", *list(mine)[:1])], infra_files=key_files)
    answer["infraAndDevOps"].update(technologies=["Docker", "npm"], summary="Docker 이미지 구성")
    insight = FakeLlm(INSIGHT_SCHEMA)
    report = await report_of(path, monkeypatch, AnswerLlm(answer), insight)
    assert ("DOCKER" in report["techstacks"]) is has_docker
    if not has_docker:
        assert "Docker 이미지 구성" not in str(report) + insight.request.prompt
        assert "Docker" not in report["detail"]["infraAndDevOps"]["technologies"]


@pytest.mark.asyncio
async def test_unverified_feature_is_not_promoted_to_key_implementation(git_repo, monkeypatch):
    path, _, commit = git_repo
    commit("feat: 팀원 작업", {"src/pay.py": "a = 1\n"}, author="mate")
    commit("feat: 내 작업", {"src/login.py": "a = 1\n"})
    answer = feature_answer([
        feature("Payment", "src/pay.py"), feature("Ghost", "src/no-such.py"), feature("Login", "src/login.py")])
    answer["keyImplementations"] = [{"title": "Login", "description": "설명", "capabilities": []}]
    answer["projectSummary"]["implemented"] = ["Login"]
    report = await report_of(path, monkeypatch, AnswerLlm(answer))
    assert [item["title"] for item in report["main"]["keyImplementations"]] == ["Login"]
    assert report["detail"]["projectSummary"]["implemented"] == ["Login"]


@pytest.mark.asyncio
async def test_sensitive_values_never_reach_the_prompt(git_repo, monkeypatch):
    path, git, commit = git_repo
    marker = "MARKER" + "x9" * 10
    secret_files = [".env", "demo/.env.production", "example/private.pem", "fake/config.secret.json", "certs/server.key"]
    commit("feat: 추가", {name: f"{marker}\n" for name in secret_files})
    git("rm", "-q", *secret_files)
    commit(f"fix: password={marker}", {
        "src/login.py": f'API_KEY = "{marker}"\nurl = "postgres://admin:{marker}@db/app"\ndef login(): pass\n',
        "src/main/resources/application.yml": f"spring:\n  password: {marker}\n  url: ${{DB_URL}}\n",
        ".env.example": "API_KEY=\n",
    })
    commit(f"fix: token={marker}", {"src/mate.py": "a = 1\n"}, author="mate")
    llm = FakeLlm(FEATURE_SCHEMA)
    await report_of(path, monkeypatch, llm)
    prompt = llm.request.prompt
    assert marker not in prompt
    assert "def login(): pass" in prompt and "${DB_URL}" in prompt and "=== .env.example" in prompt


@pytest.mark.parametrize("line", [
    "token: string", "const token = useAuthToken()", "String password = request.getPassword();",
    "password: ${DB_PASSWORD}", "accessToken: authStore.accessToken,", 'label = "비밀번호를 입력하세요"',
    "token = tokens[index1]", "private final TokenProvider2 tokenProvider2;",
])
def test_ordinary_code_is_not_masked(line):
    assert mask_secrets(line) == line


@pytest.mark.parametrize("line", [
    "key AKIA" + "ABCDEFGH12345678", "ghp_" + "a1" * 18, "Bearer eyJ" + "a1" * 10 + ".eyJ" + "b2" * 10 + ".c3c3c3c3c3",
    "A1b2" * 16, "client_secret: 'abcd1234efgh'",
    "x" * 200 + "password='abcd1234efgh'", "비밀번호password=abcd1234efgh", "spring.datasource.dbPassword=abcd1234efgh",
])
def test_known_secret_formats_are_masked(line):
    assert SECRET_MASK in mask_secrets(line)


@pytest.mark.parametrize("piece", [
    "a", "token", "token=", "password = ", "://a:", "eyJ-", "a.b-c_", "-----BEGIN PRIVATE KEY-----", " ",
])
def test_masking_stays_fast_on_long_lines(piece):
    started = time.monotonic()
    mask_secrets("token" + piece * (200_000 // len(piece)))
    assert time.monotonic() - started < 2


SYNTHETIC_SECRET = "MARKER" + "x9" * 17


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [80, 81, 120, 300, 301])
@pytest.mark.parametrize("author", ["tester", "mate"])
async def test_secret_cut_by_commit_message_limit_is_masked(git_repo, monkeypatch, length, author):
    path, _, commit = git_repo
    commit("feat: 내 작업", {"src/login.py": "a = 1\n"})
    secret = f'password="{SYNTHETIC_SECRET}"'
    message = "feat: " + "가" * (length - len(secret) - 6) + secret
    assert len(message) == length
    commit(message, {"src/other.py": "b = 1\n"}, author=author)
    llm = FakeLlm(FEATURE_SCHEMA)
    await report_of(path, monkeypatch, llm)
    assert "MARKER" not in llm.request.prompt


@pytest.mark.asyncio
async def test_secret_cut_by_diff_compression_is_masked(git_repo, monkeypatch):
    path, _, commit = git_repo
    lines = [
        f'{"public static final String LONG_NAME_" + "N" * pad} = "a", password = "{SYNTHETIC_SECRET}";'
        for pad in range(0, 240, 2)
    ]
    body = [f"    value{i} = call({i});" for i in range(4000)]
    commit("feat: 큰 파일", {"src/Big.java": "\n".join([*lines, *body, *lines]) + "\n"})
    llm = FakeLlm(FEATURE_SCHEMA)
    await report_of(path, monkeypatch, llm)
    assert "MARKER" not in llm.request.prompt and "LONG_NAME_" in llm.request.prompt


def test_private_key_is_masked_without_hiding_code_after_it():
    marker = "-----BEGIN PRIVATE " + "KEY-----"
    code = f'key = text.replace("{marker}", "")\nreturn decode(key)'
    assert "return decode(key)" in mask_secrets(code)
    assert "MARKER" not in mask_secrets(f"{marker}\nMARKERabc123\nMARKERdef\n")


def test_masking_twice_changes_nothing():
    once = mask_secrets(f'password="{SYNTHETIC_SECRET}"\ntoken={SYNTHETIC_SECRET}\nurl=db://me:{SYNTHETIC_SECRET}@host')
    assert "MARKER" not in once and mask_secrets(once) == once
