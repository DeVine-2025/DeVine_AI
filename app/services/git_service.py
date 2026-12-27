import logging
import os
import re
import stat
import shutil
import subprocess
import tempfile
import requests
import uuid
from typing import Dict, Iterator, List, Optional, Set, Tuple
from datetime import datetime
from app.errors.exceptions import GitCloneException, GitAuthException, RepoNotFoundException
from app.utils.rename_history import RenameHistory

logger = logging.getLogger(__name__)


def mask_token_in_message(message: str, token: str = None) -> str:
    if not message:
        return message

    if token:
        message = message.replace(token, "***TOKEN***")

    message = re.sub(r'(ghp_|gho_|ghu_|ghs_|ghr_)[A-Za-z0-9_]{30,}', '***TOKEN***', message)
    message = re.sub(r'x-access-token:[^@]+@', 'x-access-token:***TOKEN***@', message)
    message = re.sub(r'Bearer\s+[A-Za-z0-9_-]+', 'Bearer ***TOKEN***', message)

    return message


def get_github_user_from_token(github_token: str) -> Tuple[str, str]:
    try:
        response = requests.get(
            "https://api.github.com/user",
            headers={
                "Authorization": f"Bearer {github_token}",
                "Accept": "application/vnd.github.v3+json"
            },
            timeout=10
        )

        if response.status_code == 401:
            raise GitAuthException("GitHub 토큰이 유효하지 않습니다.")

        if response.status_code != 200:
            raise GitAuthException(f"GitHub API 오류: {response.status_code}")

        data = response.json()
        login = data.get("login")
        user_id = data.get("id")
        email = data.get("email")

        if not email:
            email = _get_github_user_email(github_token)

        noreply_email = f"{user_id}+{login}@users.noreply.github.com"

        if not email:
            email = noreply_email

        return login, email

    except requests.RequestException as e:
        raise GitAuthException(f"GitHub API 호출 실패: {str(e)}")


def _get_github_user_email(github_token: str) -> Optional[str]:
    try:
        response = requests.get(
            "https://api.github.com/user/emails",
            headers={
                "Authorization": f"Bearer {github_token}",
                "Accept": "application/vnd.github.v3+json"
            },
            timeout=10
        )

        if response.status_code == 200:
            emails = response.json()
            for email_info in emails:
                if email_info.get("primary"):
                    return email_info.get("email")
            if emails:
                return emails[0].get("email")

        return None
    except Exception:
        return None


def parse_repo_url(repo_url: str) -> dict:
    match = re.search(r"github\.com[/:]([^/]+)/([^/]+?)(?:\.git)?$", repo_url)
    if not match:
        raise GitCloneException(f"잘못된 GitHub URL 형식: {repo_url}")

    return {"owner": match.group(1), "repo": match.group(2)}


def _get_github_user_node_id(login: str, github_token: str) -> Optional[str]:
    """GitHub REST API로 유저의 GraphQL node_id를 조회한다."""
    try:
        response = requests.get(
            f"https://api.github.com/users/{login}",
            headers={
                "Authorization": f"Bearer {github_token}",
                "Accept": "application/vnd.github.v3+json",
            },
            timeout=10,
        )
        if response.status_code == 200:
            return response.json().get("node_id")
        return None
    except Exception:
        return None


def get_user_author_identities_from_github(
    owner: str, repo: str, login: str, github_token: str
) -> Optional[Dict[str, Set[str]]]:
    """GitHub GraphQL API로 특정 유저의 커밋에서 사용된 모든 author 이름/이메일을 조회한다.

    GraphQL의 history(author: { id }) 필터는 GitHub User ID 기반으로 매칭하므로
    계정에 등록된 모든 이메일 변형을 정확하게 잡아낸다.

    Returns:
        {"names": {"name1", "name2"}, "emails": {"email1", "email2"}} — 성공
        None — API 호출 실패 (호출자가 기존 방식으로 fallback)
    """
    node_id = _get_github_user_node_id(login, github_token)
    if not node_id:
        return None

    names: Set[str] = set()
    emails: Set[str] = set()
    cursor = None
    max_pages = 50

    try:
        for _ in range(max_pages):
            after_clause = f', after: "{cursor}"' if cursor else ""
            query = """
            query($owner: String!, $repo: String!, $authorId: ID!) {
              repository(owner: $owner, name: $repo) {
                defaultBranchRef {
                  target {
                    ... on Commit {
                      history(author: { id: $authorId }, first: 100%s) {
                        totalCount
                        pageInfo { hasNextPage endCursor }
                        nodes {
                          author { name email }
                        }
                      }
                    }
                  }
                }
              }
            }
            """ % after_clause

            response = requests.post(
                "https://api.github.com/graphql",
                headers={
                    "Authorization": f"Bearer {github_token}",
                    "Content-Type": "application/json",
                },
                json={
                    "query": query,
                    "variables": {
                        "owner": owner,
                        "repo": repo,
                        "authorId": node_id,
                    },
                },
                timeout=15,
            )

            if response.status_code != 200:
                return None

            result = response.json()
            if "errors" in result:
                return None

            history = (
                result.get("data", {})
                .get("repository", {})
                .get("defaultBranchRef", {})
                .get("target", {})
                .get("history", {})
            )

            for node in history.get("nodes", []):
                author = node.get("author", {})
                if author.get("name"):
                    names.add(author["name"])
                if author.get("email"):
                    emails.add(author["email"])

            page_info = history.get("pageInfo", {})
            if not page_info.get("hasNextPage"):
                break
            cursor = page_info.get("endCursor")

        return {"names": names, "emails": emails}
    except Exception:
        return None


def clone_repository(repo_url: str, github_token: str, temp_base_dir: str = "./temp") -> str:
    repo_info = parse_repo_url(repo_url)
    owner = repo_info["owner"]
    repo = repo_info["repo"]

    unique_id = uuid.uuid4().hex[:8]
    temp_dir = os.path.join(temp_base_dir, f"git-{owner}-{repo}-{unique_id}")

    os.makedirs(temp_dir, exist_ok=True)

    clone_url = f"https://x-access-token:{github_token}@github.com/{owner}/{repo}.git"

    try:
        result = subprocess.run(
            ["git", "clone", "--single-branch", clone_url, temp_dir],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=300
        )

        if result.returncode != 0:
            error_msg = result.stderr.lower()

            if "authentication" in error_msg or "401" in error_msg:
                raise GitAuthException("GitHub 인증 실패. 토큰을 확인해주세요.")

            if "not found" in error_msg or "404" in error_msg:
                raise RepoNotFoundException(f"레포지토리를 찾을 수 없습니다: {owner}/{repo}")

            raise GitCloneException(f"Git 클론 실패: {mask_token_in_message(result.stderr, github_token)}")

        return temp_dir

    except subprocess.TimeoutExpired:
        cleanup_directory(temp_dir)
        raise GitCloneException("Git 클론 시간 초과")

    except (GitAuthException, RepoNotFoundException, GitCloneException):
        cleanup_directory(temp_dir)
        raise

    except Exception as e:
        cleanup_directory(temp_dir)
        raise GitCloneException(f"Git 클론 중 오류 발생: {mask_token_in_message(str(e), github_token)}")


def cleanup_directory(dir_path: str):
    def remove_readonly(func, path, excinfo):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except Exception:
            pass

    try:
        if os.path.exists(dir_path):
            shutil.rmtree(dir_path, onerror=remove_readonly)
    except Exception:
        pass


def create_mailmap(dir_path: str, canonical_name: str, emails: List[str]):
    """클론된 레포에 .mailmap 파일 생성. 첫 번째 이메일을 canonical로 사용."""
    if not emails:
        return
    canonical_email = emails[0]
    lines = []
    # 같은 이메일로 다른 이름을 사용한 커밋도 canonical_name으로 통합
    lines.append(f"{canonical_name} <{canonical_email}>")
    for email in emails[1:]:
        lines.append(f"{canonical_name} <{canonical_email}> <{email}>")
    mailmap_path = os.path.join(dir_path, ".mailmap")
    with open(mailmap_path, "w") as f:
        f.write("\n".join(lines) + "\n")


def get_commit_count(dir_path: str) -> int:
    try:
        result = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            cwd=dir_path
        )
        return int(result.stdout.strip()) if result.returncode == 0 else 0
    except Exception:
        return 0


def get_commit_history(dir_path: str, author_name: str = None, author_email: str = None, author_emails: List[str] = None) -> list:
    all_commits = {}

    search_terms = []
    if author_emails:
        for email in author_emails:
            search_terms.append(email)
            if "noreply.github.com" in email:
                parts = email.split("+")
                if len(parts) > 1:
                    username_part = parts[1].split("@")[0]
                    search_terms.append(username_part)
    elif author_email:
        search_terms.append(author_email)
        if "noreply.github.com" in author_email:
            parts = author_email.split("+")
            if len(parts) > 1:
                username_part = parts[1].split("@")[0]
                search_terms.append(username_part)
    if author_name:
        search_terms.append(author_name)

    if not search_terms:
        return []

    for search_term in search_terms:
        try:
            cmd = [
                "git", "log",
                "--format=%H|%an|%ae|%aI|%s",
                "--no-merges",
                "--author", search_term
            ]

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                cwd=dir_path
            )

            if result.returncode != 0:
                continue

            for line in result.stdout.strip().split("\n"):
                if not line:
                    continue
                parts = line.split("|", 4)
                if len(parts) >= 5:
                    commit_hash = parts[0]
                    if commit_hash not in all_commits:
                        all_commits[commit_hash] = {
                            "hash": commit_hash,
                            "author": parts[1],
                            "email": parts[2],
                            "date": parts[3],
                            "message": parts[4]
                        }
        except Exception:
            continue

    sorted_commits = sorted(all_commits.values(), key=lambda x: x["date"], reverse=True)
    return sorted_commits


IGNORED_DIFF_EXTENSIONS = {
    ".svg", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".bmp",
    ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".lock", ".map", ".min.js", ".min.css"
}


IGNORED_CONTRIBUTOR_FILES = (*IGNORED_DIFF_EXTENSIONS, "package-lock.json", "pnpm-lock.yaml")


def _new_path(diff_header: str) -> Optional[str]:
    """'diff --git a/경로 b/경로'에서 바뀐 뒤 경로를 꺼낸다."""
    paths = diff_header.removeprefix("diff --git ")
    middle = len(paths) // 2
    old, new = paths[:middle], paths[middle + 1:]
    if old[2:] == new[2:]:
        return new[2:]
    return paths.rpartition(" b/")[2] if " b/" in paths else None


def iter_commit_diffs(dir_path: str, commit_hashes: List[str]) -> Iterator[Tuple[str, List[dict]]]:
    """커밋별 (해시, 파일 변경 목록)을 받은 순서대로 돌려준다. git은 한 번만 실행하고 출력을 흘려 읽는다."""
    if not commit_hashes:
        return
    with tempfile.TemporaryFile("w+", encoding="ascii") as hashes:
        hashes.write("\n".join(commit_hashes) + "\n")
        hashes.seek(0)
        process = subprocess.Popen(
            ["git", "-c", "core.quotepath=off", "show", "-M", "--no-walk=unsorted",
             "--format=%x01%H", "--unified=3", "--stdin"],
            stdin=hashes,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding='utf-8',
            errors='replace',
            cwd=dir_path
        )
    with process:
        commit_hash = None
        files: List[dict] = []
        current = None
        for line in process.stdout:
            line = line.rstrip("\n")
            if line.startswith("\x01"):
                if commit_hash:
                    yield commit_hash, files
                commit_hash, files, current = line[1:], [], None
            elif line.startswith("diff --git"):
                path = _new_path(line)
                current = None
                if path and os.path.splitext(path)[1].lower() not in IGNORED_DIFF_EXTENSIONS:
                    current = {"path": path, "added": [], "deleted": [], "renamed": False}
                    files.append(current)
            elif current is None:
                continue
            elif line.startswith("rename from "):
                current["renamed"] = True
            elif line.startswith("+") and not line.startswith("+++"):
                current["added"].append(line[1:])
            elif line.startswith("-") and not line.startswith("---"):
                current["deleted"].append(line[1:])
        if commit_hash:
            yield commit_hash, files
    if process.returncode != 0:
        raise RuntimeError(f"커밋 변경 내역을 읽지 못했습니다 (git 종료 코드 {process.returncode})")


def analyze_contributor_changes(
    dir_path: str,
    author_name: str,
    author_email: str = None,
    author_emails: List[str] = None,
    max_added_lines: int = 999,
    max_deleted_lines: int = 999
) -> dict:
    commits = get_commit_history(dir_path, author_name, author_email, author_emails)

    file_changes = {}
    commit_messages = []
    total_added = 0
    total_deleted = 0
    max_restructured = 0

    commits_by_hash = {commit["hash"]: commit for commit in commits}
    for commit_hash, files in iter_commit_diffs(dir_path, list(commits_by_hash)):
        commit = commits_by_hash[commit_hash]
        commit_messages.append(commit["message"])

        total_added += sum(len(file["added"]) for file in files)
        total_deleted += sum(len(file["deleted"]) for file in files)
        max_restructured = max(max_restructured, sum(1 for file in files if file["renamed"] or file["deleted"]))

        for file in files:
            path = file["path"]
            if path not in file_changes:
                file_changes[path] = {
                    "commits": 0,
                    "totalAdded": 0,
                    "totalDeleted": 0,
                    "changes": []
                }

            file_changes[path]["commits"] += 1
            file_changes[path]["totalAdded"] += len(file["added"])
            file_changes[path]["totalDeleted"] += len(file["deleted"])
            file_changes[path]["changes"].append({
                "commit": commit_hash,
                "date": commit["date"][:10],
                "message": commit["message"],
                "addedCount": len(file["added"]),
                "added": file["added"][:max_added_lines],
                "deleted": file["deleted"][:max_deleted_lines]
            })

    return {
        "commits": commits,
        "files": file_changes,
        "stats": {
            "totalCommits": len(commits),
            "totalAdded": total_added,
            "totalDeleted": total_deleted,
            "filesModified": len(file_changes),
            "maxRestructuredFiles": max_restructured
        },
        "commitMessages": commit_messages
    }


def get_development_period(dir_path: str) -> str:
    try:
        first_result = subprocess.run(
            ["git", "log", "--diff-filter=A", "--format=%aI", "--all"],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            cwd=dir_path
        )

        last_result = subprocess.run(
            ["git", "log", "--format=%aI", "-1"],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            cwd=dir_path
        )

        if first_result.returncode != 0 or last_result.returncode != 0:
            return "알 수 없음"

        dates = first_result.stdout.strip().split('\n')
        dates = [d[:10] for d in dates if d.strip()]

        if not dates:
            return "알 수 없음"

        dates.sort()
        first_date = dates[0]
        last_date = last_result.stdout.strip()[:10]

        first_dt = datetime.strptime(first_date, "%Y-%m-%d")
        last_dt = datetime.strptime(last_date, "%Y-%m-%d")

        days = (last_dt - first_dt).days

        if days < 7:
            return "약 1주일 미만"
        elif days < 30:
            weeks = days // 7
            return f"약 {weeks}주"
        elif days < 365:
            months = days // 30
            return f"약 {months}개월"
        else:
            years = days // 365
            remaining_months = (days % 365) // 30
            if remaining_months > 0:
                return f"약 {years}년 {remaining_months}개월"
            return f"약 {years}년"

    except Exception:
        return "알 수 없음"


def get_all_contributors_summary(dir_path: str, exclude_author: str = None, exclude_emails: List[str] = None) -> dict:
    """본인을 뺀 기여자별 커밋 수, 파일별 추가 줄 수, 커밋 제목(최신순)"""
    try:
        result = subprocess.run(
            ["git", "-c", "core.quotepath=off", "log", "--no-merges", "--numstat", "--format=%x01%aN%x02%aE%x02%s"],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            cwd=dir_path
        )

        if result.returncode != 0:
            return {}

        exclude_emails_lower = {e.lower() for e in exclude_emails or []}

        contributors = {}
        for block in result.stdout.split("\x01")[1:]:
            header, _, numstat = block.partition("\n")
            name, email, subject = header.split("\x02", 2)
            if exclude_author and name.lower() == exclude_author.lower():
                continue
            if email.lower() in exclude_emails_lower:
                continue

            contributor = contributors.setdefault(name, {"commits": 0, "files": {}, "subjects": []})
            contributor["commits"] += 1
            contributor["subjects"].append(subject)
            for line in numstat.splitlines():
                columns = line.split("\t", 2)
                if len(columns) != 3:
                    continue
                added, _, path = columns
                if not added.isdigit() or path.lower().endswith(IGNORED_CONTRIBUTOR_FILES):
                    continue
                path = _renamed_to(path)
                contributor["files"][path] = contributor["files"].get(path, 0) + int(added)

        return contributors
    except Exception:
        return {}


def get_rename_history(dir_path: str) -> RenameHistory:
    """모든 기여자가 옮기거나 이름을 바꾼 기록을 읽는다."""
    def log(*options: str) -> str:
        return subprocess.run(
            ["git", "log", *options],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            cwd=dir_path
        ).stdout

    history = RenameHistory()
    try:
        history.positions = {commit: index for index, commit in enumerate(log("--format=%H").split())}
        for block in log("-M", "--diff-filter=R", "--name-status", "-z", "--format=%x01%H").split("\x01")[1:]:
            commit_hash, _, changes = block.partition("\0")
            fields = changes.lstrip("\n").split("\0")
            for _, old, new in zip(fields[::3], fields[1::3], fields[2::3]):
                history.renames.setdefault(old, []).append((history.positions[commit_hash], new))
    except Exception as e:
        logger.warning(f"파일 이동 기록을 읽지 못해 현재 경로만 집계합니다: {e}")
        return RenameHistory()
    return history


def _renamed_to(path: str) -> str:
    """numstat의 'src/{a => b}/c.ts', 'a.ts => b.ts' 표기를 바뀐 뒤 경로로 바꾼다."""
    path = re.sub(r"\{.*? => (.*?)\}", r"\1", path)
    return path.split(" => ")[-1].replace("//", "/")
