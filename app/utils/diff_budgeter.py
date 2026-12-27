"""
Diff & Tree Budgeter v3 (상한선, 비례 절단, 구조 압축 및 인프라 분리 모듈)

v3 고도화 기능:
1) Code Outliner 연동: 단일 거대 파일(1,000줄 이상)에서 함수/클래스 시그니처 우선 보존 및 본문 압축
2) Dedicated Infra Budget: 비즈니스 로직 diff와 인프라/설정 diff를 분리하여 인프라 기여 독립 보장
3) 디렉토리 트리 상한선 보존
"""

import logging
from typing import Dict, Any, Tuple, List

from app.utils.code_outliner import compress_diff_block
from app.utils.infra_detector import partition_file_changes

logger = logging.getLogger(__name__)

DEFAULT_MAX_BUSINESS_DIFF_CHARS = 60_000   # 비즈니스 로직 diff 상한
DEFAULT_MAX_INFRA_DIFF_CHARS = 25_000      # 인프라/설정 diff 전용 독립 예산
DEFAULT_MAX_TREE_CHARS = 35_000            # 디렉토리 트리 상한
MAX_COMMIT_MESSAGES_CHARS = 15_000         # 커밋 메시지 전체 상한
MAX_DIFF_MESSAGE_CHARS = 80                # diff 안에 적는 커밋 제목 상한
MAX_COMMIT_MESSAGE_CHARS = 300             # 커밋 메시지 1건 상한


def _format_change(change: Dict[str, Any]) -> str:
    text = f"[{change.get('date', '')}] {change.get('message', '')[:MAX_DIFF_MESSAGE_CHARS]}\n"
    if change.get("added"):
        text += "+추가:\n" + "\n".join(change["added"]) + "\n"
    if change.get("deleted"):
        text += "-삭제:\n" + "\n".join(change["deleted"]) + "\n"
    return text


def _format_changes(changes: List[Dict[str, Any]], max_chars: int, max_commits: int) -> Tuple[str, bool]:
    """(본문, 생략 여부). 상한 안이면 모든 커밋을, 넘으면 최신 커밋 절반과 변경량이 큰 커밋 절반을 담는다."""
    texts = [_format_change(change) for change in changes]
    if len(texts) <= max_commits or sum(map(len, texts)) <= max_chars:
        return "".join(texts), False

    latest = max_commits // 2
    largest = sorted(range(latest, len(texts)), key=lambda i: len(texts[i]), reverse=True)[:max_commits - latest]
    chosen = [*range(latest), *sorted(largest)]
    return "".join(texts[i] for i in chosen) + f"[그 외 커밋 {len(texts) - len(chosen)}개 생략]\n", True


def _split_budget(sizes: List[int], total: int, minimum: int) -> List[int]:
    """합이 total을 넘지 않게 파일별 몫을 정한다. 최소 몫을 먼저 주고 나머지를 남은 크기에 비례해 나눈다."""
    base = [min(size, minimum, total // len(sizes)) for size in sizes]
    rest = [size - reserved for size, reserved in zip(sizes, base)]
    ratio = max(total - sum(base), 0) / max(sum(rest), 1)
    return [reserved + int(size * ratio) for reserved, size in zip(base, rest)]


def _format_and_budget_file_group(
    files: Dict[str, Any],
    max_total_chars: int,
    max_files: int = 35,
    max_commits_per_file: int = 8,
    min_chars_per_file: int = 350,
    per_file_collapse_threshold: int = 5000,
) -> Tuple[str, bool]:
    """단일 그룹(비즈니스 또는 인프라)의 파일들을 구조 압축 및 비례 절단. 빠진 내용이 있으면 두 번째 값이 True"""
    if not files:
        return "", False

    # 커밋 수 및 라인 변경량 기준 정렬
    sorted_files = sorted(
        files.items(),
        key=lambda item: (
            item[1].get("commits", 0),
            sum(len(c.get("added", [])) + len(c.get("deleted", [])) for c in item[1].get("changes", []))
        ),
        reverse=True
    )[:max_files]

    raw_blocks: List[Tuple[str, str]] = []
    is_truncated = len(files) > max_files
    for path, data in sorted_files:
        body, omitted = _format_changes(data.get("changes", []), per_file_collapse_threshold, max_commits_per_file)
        raw_blocks.append((path, f"\n=== {path} (커밋 {data.get('commits', 1)}회) ===\n{body}"))
        is_truncated = is_truncated or omitted
    file_blocks = [compress_diff_block(path, raw, per_file_collapse_threshold) for path, raw in raw_blocks]
    total_chars = sum(map(len, file_blocks))

    if total_chars <= max_total_chars:
        return "".join(file_blocks), is_truncated or any(block != raw for (_, raw), block in zip(raw_blocks, file_blocks))

    # 전체 상한을 넘으면 파일별 몫을 줄여 원문에서 다시 압축한다
    budgets = _split_budget([len(block) for block in file_blocks], max_total_chars, min_chars_per_file)
    return "".join(
        compress_diff_block(path, raw, budget)
        for (path, raw), budget in zip(raw_blocks, budgets)
    ), True


def budget_file_changes_v3(
    files: Dict[str, Any],
    max_business_chars: int = DEFAULT_MAX_BUSINESS_DIFF_CHARS,
    max_infra_chars: int = DEFAULT_MAX_INFRA_DIFF_CHARS,
) -> Tuple[str, str, bool]:
    """
    v3 이원화 Diff 예산 배분 함수.
    비즈니스 로직과 인프라/설정 파일을 분리하여 독립 예산을 부여하고 구조 압축을 적용합니다.

    Returns:
        (business_diff, infra_diff, is_truncated)
    """
    business_files, infra_files = partition_file_changes(files)
    logger.info(
        f"[DiffBudgeterV3] 파일 이원화 분리: 비즈니스 로직 {len(business_files)}개, 인프라/설정 {len(infra_files)}개"
    )

    # 인프라가 쓰고 남은 예산은 비즈니스 로직에 넘긴다
    infra_diff, i_trunc = _format_and_budget_file_group(
        infra_files,
        max_total_chars=max_infra_chars,
        max_files=20,
        per_file_collapse_threshold=4500
    )

    business_diff, b_trunc = _format_and_budget_file_group(
        business_files,
        max_total_chars=max_business_chars + max(0, max_infra_chars - len(infra_diff)),
        max_files=35,
        per_file_collapse_threshold=6000
    )

    is_truncated = b_trunc or i_trunc
    logger.info(
        f"[DiffBudgeterV3] 예산 배정 완료 -> 비즈니스: {len(business_diff):,}자, 인프라: {len(infra_diff):,}자"
    )
    return business_diff, infra_diff, is_truncated


def budget_commit_messages(messages: List[str]) -> str:
    """최신 커밋부터 상한까지만 담는다."""
    lines = []
    used = 0
    for message in messages:
        line = message[:MAX_COMMIT_MESSAGE_CHARS]
        used += len(line) + 1
        if used > MAX_COMMIT_MESSAGES_CHARS:
            break
        lines.append(line)
    return "\n".join(lines)


def budget_tree_structure(
    tree_text: str,
    max_chars: int = DEFAULT_MAX_TREE_CHARS
) -> Tuple[str, bool]:
    """디렉토리 트리 문자열이 상한을 넘으면 상위 핵심 구조 위주로 절단"""
    if len(tree_text) <= max_chars:
        return tree_text, False

    lines = tree_text.splitlines()
    truncated_lines = []
    current_chars = 0

    for line in lines:
        if current_chars + len(line) + 1 > max_chars - 300:
            truncated_lines.append("... (하위 디렉토리 생략 - 디렉토리 트리 상한 도달)")
            break
        truncated_lines.append(line)
        current_chars += len(line) + 1

    return "\n".join(truncated_lines), True
