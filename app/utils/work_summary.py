import posixpath
from typing import Any, Dict, Iterable, Set

from app.utils.infra_detector import is_infra_file

NON_FEATURE_MARKERS = (".stories.", ".config.")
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


def summarize_author_work(files: Dict[str, Any], valid_paths: Set[str]) -> str:
    """본인이 많이 작성한 폴더와 파일을 줄 수 순으로 요약한다. 지금 저장소에 없는 파일은 뺀다."""
    lines_by_path = {
        path: data["totalAdded"] for path, data in files.items()
        if path in valid_paths and data["totalAdded"] > 0 and not is_infra_file(path)
        and not any(marker in path for marker in NON_FEATURE_MARKERS)
    }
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
