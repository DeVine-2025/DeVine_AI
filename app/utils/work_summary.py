import posixpath
from collections import Counter
from typing import Any, Dict, Iterable, Optional, Set

from app.utils.infra_detector import is_infra_file
from app.utils.rename_history import RenameHistory

NON_FEATURE_MARKERS = (".stories.", ".config.")
GENERATED_DIRS = {"node_modules", ".next", "__pycache__", ".venv", "venv"}
GENERATED_ROOT_DIRS = {"vendor", "dist", "build", "coverage"}
MAX_DIRECTORIES = 25
MAX_AREAS = 12
MAX_FILES_PER_AREA = 3
MAX_CONTRIBUTORS = 10
MAX_CONTRIBUTOR_AREAS = 6
MAX_CONTRIBUTOR_SUBJECTS = 8
MAX_SUBJECT_CHARS = 80


def _group_by_directory(lines_by_path: Dict[str, int]) -> list:
    areas: Dict[str, Dict[str, int]] = {}
    for path, lines in lines_by_path.items():
        areas.setdefault(posixpath.dirname(path) or "(루트)", {})[posixpath.basename(path)] = lines
    return sorted(areas.items(), key=lambda area: sum(area[1].values()), reverse=True)


def _is_generated(path: str) -> bool:
    folders = path.split("/")[:-1]
    return bool(folders) and (folders[0] in GENERATED_ROOT_DIRS or not GENERATED_DIRS.isdisjoint(folders))


def summarize_directories(paths: Iterable[str]) -> str:
    """파일이 많은 폴더부터 파일 수를 적는다."""
    counts = Counter(posixpath.dirname(path) or "(루트)" for path in paths if not _is_generated(path))
    return "\n".join(f"- {directory}: {count}개" for directory, count in counts.most_common(MAX_DIRECTORIES))


def current_author_paths(files: Dict[str, Any], valid_paths: Set[str], history: RenameHistory) -> Set[str]:
    """본인이 내용을 고친 파일의 현재 경로. 이름만 바꾸거나 지우기만 한 파일과 없어진 파일은 뺀다."""
    paths = {
        history.current_path(original, change["commit"], valid_paths)
        for original, data in files.items()
        for change in data["changes"]
        if not change["removed"] and (change["addedCount"] or change["deleted"])
    }
    return paths - {None}


def summarize_author_work(
    files: Dict[str, Any], valid_paths: Set[str], history: Optional[RenameHistory] = None
) -> str:
    """본인이 많이 작성한 폴더와 파일을 줄 수 순으로 요약한다. 옮긴 파일은 현재 경로로 합치고, 없어진 파일은 뺀다."""
    lines_by_path: Dict[str, int] = {}
    history = history or RenameHistory()
    for original, data in files.items():
        for change in data["changes"]:
            path = history.current_path(original, change["commit"], valid_paths)
            if path is None or not change["addedCount"] or is_infra_file(path) or _is_generated(path):
                continue
            if any(marker in path for marker in NON_FEATURE_MARKERS):
                continue
            lines_by_path[path] = lines_by_path.get(path, 0) + change["addedCount"]

    summary = []
    for directory, names in _group_by_directory(lines_by_path)[:MAX_AREAS]:
        top = sorted(names.items(), key=lambda item: item[1], reverse=True)[:MAX_FILES_PER_AREA]
        summary.append(f"- {directory}: +{sum(names.values()):,}줄 ({', '.join(f'{name} +{lines:,}' for name, lines in top)})")
    return "\n".join(summary)


def summarize_other_contributors(contributors: Dict[str, Dict[str, Any]]) -> str:
    """다른 기여자의 커밋 수, 작업 폴더, 커밋 제목을 요약한다. 기능 추가(feat) 커밋을 먼저 보여준다."""
    ranked = sorted(contributors.items(), key=lambda item: item[1]["commits"], reverse=True)
    summary = []
    for name, data in ranked[:MAX_CONTRIBUTORS]:
        summary.append(f"- {name}: {data['commits']}커밋")
        areas = _group_by_directory(data.get("files", {}))[:MAX_CONTRIBUTOR_AREAS]
        if areas:
            summary.append(f"  작업 폴더: {', '.join(directory for directory, _ in areas)}")
        subjects = _unique(subject[:MAX_SUBJECT_CHARS] for subject in data.get("subjects", []))
        subjects.sort(key=lambda subject: "feat" not in subject.lower())
        if subjects:
            summary.append(f"  커밋: {' / '.join(subjects[:MAX_CONTRIBUTOR_SUBJECTS])}")
    return "\n".join(summary)


def _unique(items: Iterable[str]) -> list:
    return list(dict.fromkeys(items))
