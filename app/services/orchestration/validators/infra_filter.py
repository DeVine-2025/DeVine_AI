import posixpath
import re
from typing import Any, Collection, Dict, Set

CONTAINER_PATTERNS = {
    "DOCKER": re.compile(r"docker|도커|^compose\.ya?ml$", re.IGNORECASE),
    "KUBERNETES": re.compile(r"kubernetes|kubectl|\bk8s\b|\bhelm\b|쿠버네티스", re.IGNORECASE),
}
DOCUMENT_EXTENSIONS = {".md", ".mdx", ".txt", ".rst", ".adoc"}


def no_infra_work() -> Dict[str, Any]:
    return {"hasInfraWork": False, "technologies": [], "summary": "", "keyFiles": []}


def find_container_techstacks(files: Dict[str, Any]) -> Set[str]:
    """본인이 고친 파일의 경로나 추가한 코드에서 확인되는 컨테이너 기술. 문서에 언급만 한 것은 세지 않는다."""
    found = set()
    for path, data in files.items():
        if posixpath.splitext(path)[1].lower() in DOCUMENT_EXTENSIONS:
            continue
        for name, pattern in CONTAINER_PATTERNS.items():
            if name not in found and (
                any(map(pattern.search, path.split("/")))
                or any(pattern.search(line) for change in data["changes"] for line in change["added"])
            ):
                found.add(name)
    return found


def drop_unsupported_infra(
    stage1: Dict[str, Any], infra_changes: str, own_containers: Collection[str]
) -> Dict[str, Any]:
    """본인 변경에서 확인되지 않는 인프라 기여와 컨테이너 기술을 뺀다."""
    unsupported = {name: pattern for name, pattern in CONTAINER_PATTERNS.items() if name not in own_containers}
    infra = stage1.get("infraAndDevOps") or no_infra_work()
    return {
        **stage1,
        "infraAndDevOps": _drop_technologies(infra, unsupported) if infra_changes else no_infra_work(),
        "techstacks": [name for name in stage1.get("techstacks", []) if name not in unsupported],
    }


def _drop_technologies(infra: Dict[str, Any], unsupported: Dict[str, re.Pattern]) -> Dict[str, Any]:
    def is_unsupported(text: str) -> bool:
        return any(pattern.search(text) for pattern in unsupported.values())

    technologies = [name for name in infra["technologies"] if not is_unsupported(name)]
    summary = infra["summary"]
    if is_unsupported(summary):
        if not technologies:
            return no_infra_work()
        summary = f"{', '.join(technologies)} 관련 설정 변경"
    return {**infra, "technologies": technologies, "summary": summary}
