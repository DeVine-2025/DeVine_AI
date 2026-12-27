"""
Code Outliner (구조적 구문 압축기)

대용량 단일 파일(1,000줄 이상)에서 단순 Head-Truncation으로 인해
파일 후반부의 핵심 함수/알고리즘이 누락되는 문제를 방지합니다.

- 주요 클래스, 함수 시그니처, 인터페이스, 반환 타입, 데코레이터 우선 보존
- 긴 함수 본문 내부의 반복/더미 로직을 `... [N lines collapsed] ...`로 축약
- 언어별 시그니처 정규식 기반 (Python, TS/JS, Java, Kotlin, Go, Rust, SQL, IaC)
"""

import logging
import re
from itertools import groupby
from typing import List, Tuple

logger = logging.getLogger(__name__)

_MODIFIER = (
    r"(?:public|private|protected|internal|static|final|abstract|synchronized|default|native|open|override"
    r"|suspend|inline|sealed|data|inner|async|unsafe|export|readonly|pub(?:\([^)]*\))?)"
)
_NOT_DECLARATION = (
    r"(?:if|else|for|while|switch|catch|try|do|return|new|throw|await|yield|case|when|match|with|using"
    r"|delete|typeof|defer|go|select|function|super|this|synchronized)"
)
MAX_SIGNATURE_LINE_CHARS = 300
CONTEXT_LINES = 3
MARKER_CHARS = 20
EXIT_PREFIXES = ("+return", "-return", "+throw", "+yield", "return ", "throw ")

# 각 언어별 클래스/함수/인터페이스 선언부 시그니처 정규식
SIGNATURE_PATTERNS = [
    # Python
    re.compile(r"^\s*(async\s+def|def|class)\s+[A-Za-z0-9_]+"),
    re.compile(r"^\s*@[A-Za-z0-9_.]+"),
    # TypeScript / JavaScript
    re.compile(r"^\s*(export\s+)?(default\s+)?(async\s+)?function(\s+\*|\s+)[A-Za-z0-9_]+"),
    re.compile(r"^\s*(export\s+)?(default\s+)?(class|interface|type|enum)\s+[A-Za-z0-9_]+"),
    re.compile(r"^\s*(export\s+)?(const|let|var)\s+[A-Za-z0-9_]+\s*=\s*(async\s*)?\("),
    re.compile(r"^\s*(export\s+)?(const|let|var)\s+[A-Za-z0-9_]+\s*:\s*[A-Za-z0-9_<>[\]]+\s*="),
    # Express 등 콜백 방식 라우트: router.get('/items', ...)
    re.compile(r"^[\w$]+\.(?:get|post|put|patch|delete|all|use|route)\(\s*['\"`]/"),
    # Java / Kotlin / Rust 타입과 함수
    re.compile(rf"^(?:{_MODIFIER}\s+)*(?:class|interface|record|enum|object|struct|trait|fun|fn)\s+[A-Za-z_<]"),
    re.compile(r"^(?:unsafe\s+)?impl\b[^=;]*\{"),
    # Java / TS 메서드 (제어자가 있는 선언, 제어자 없는 선언)
    re.compile(rf"^(?:{_MODIFIER}\s+)+(?:[\w.$<>\[\],?&]+\s+)*[\w$]+\s*\("),
    re.compile(rf"^(?!{_NOT_DECLARATION}\b)(?:[\w.$<>\[\],?]+\s+)*[\w$]+\s*\([^=]*\)[^=;(]*\{{$"),
    re.compile(rf"^(?!{_NOT_DECLARATION}\b)(?:[\w.$<>\[\],?]+\s+)+[\w$]+\s*\([^=]*\)\s*;$"),
    # Go
    re.compile(r"^\s*func\s+(\([A-Za-z0-9_* ]+\)\s+)?[A-Za-z0-9_]+"),
    # SQL / Migration
    re.compile(r"^\s*(CREATE|ALTER|DROP)\s+(TABLE|INDEX|VIEW|PROCEDURE|FUNCTION)\s+", re.IGNORECASE),
    # IaC / Terraform / Docker
    re.compile(r"^\s*(resource|variable|output|module|data)\s+\"[A-Za-z0-9_-]+\"", re.IGNORECASE),
    re.compile(r"^\s*(FROM|RUN|COPY|ADD|ENTRYPOINT|CMD|ENV|EXPOSE)\s+", re.IGNORECASE),
]


def is_signature_line(line: str) -> bool:
    """라인이 클래스, 함수, 인터페이스 등의 핵심 시그니처인지 판별"""
    stripped = line.strip()
    if not stripped or stripped.startswith(("//", "#", "/*", "*")):
        return False
    # + 로 시작하는 diff 라인 처리
    if stripped.startswith("+") and not stripped.startswith("+++"):
        stripped = stripped[1:].strip()

    head = stripped[:MAX_SIGNATURE_LINE_CHARS]
    return any(pat.search(head) for pat in SIGNATURE_PATTERNS)


def _keep_order(lines: List[str]) -> Tuple[List[int], List[int], List[int]]:
    """(헤더, 추가한 시그니처, 그 주변 순 / 나머지를 들여쓰기가 얕은 순 / 나머지를 순서대로). 같은 순위는 파일 양 끝부터 고른다."""
    ranked = []
    remaining_context = 0
    in_deleted = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        indent = 0
        if line.startswith(("===", "[", "+추가:", "-삭제:")):
            rank = 0
            if line.startswith(("+추가:", "-삭제:")):
                in_deleted = line.startswith("-")
        elif stripped.startswith("@") and is_signature_line(line):
            # 경로나 이름이 담긴 어노테이션만 먼저 남긴다 (예: @GetMapping("/reports"))
            rank = 2 if '"' in stripped or "'" in stripped else 3
            indent = len(line) - len(line.lstrip())
        elif is_signature_line(line) and not in_deleted:
            rank = 1
            remaining_context = CONTEXT_LINES
        elif remaining_context > 0 or stripped.startswith(EXIT_PREFIXES):
            rank = 2
            remaining_context = max(0, remaining_context - 1)
        elif any(char.isalnum() for char in stripped):
            rank = 3
            indent = len(line) - len(line.lstrip())
        else:
            continue
        ranked.append((rank, indent, min(index, len(lines) - 1 - index), index))
    ranked.sort()
    rest = [item for item in ranked if item[0] == 3]
    return (
        [item[-1] for item in ranked if item[0] < 3],
        [item[-1] for item in rest],
        [item[-1] for item in sorted(rest, key=lambda item: item[2])],
    )


def compress_diff_block(file_path: str, diff_text: str, target_max_chars: int = 6000) -> str:
    """상한을 넘는 파일은 중요한 줄부터 상한까지 담고, 빠진 구간은 생략된 줄 수로 표시한다."""
    if len(diff_text) <= target_max_chars:
        return diff_text

    lines = diff_text.splitlines()
    max_line_chars = max(MAX_SIGNATURE_LINE_CHARS, target_max_chars // len(lines))
    lines = [line if len(line) <= max_line_chars else line[:max_line_chars - 1] + "…" for line in lines]

    kept = [False] * len(lines)
    used = MARKER_CHARS

    def fill(indexes: List[int], limit: int) -> None:
        nonlocal used
        for index in indexes:
            gaps_after = (index > 0 and not kept[index - 1]) + (index < len(lines) - 1 and not kept[index + 1])
            cost = len(lines[index]) + 1 + MARKER_CHARS * (gaps_after - 1)
            if not kept[index] and used + cost <= limit:
                kept[index] = True
                used += cost

    important, shallow, in_place = _keep_order(lines)
    fill(important, target_max_chars)
    # 남은 자리의 절반은 얕은 줄로 전체 구조를, 나머지는 이어지는 원문으로 내용을 보여준다
    fill(shallow, (used + target_max_chars) // 2)
    fill(in_place, target_max_chars)

    output: List[str] = []
    for keep, group in groupby(zip(kept, lines), key=lambda item: item[0]):
        block = [line for _, line in group]
        marker = f"... [{len(block)}줄 생략]"
        # 생략 표시보다 짧은 구간은 원문을 그대로 둔다
        output += block if keep or len("\n".join(block)) <= len(marker) else [marker]

    compressed_text = "\n".join(output) + "\n"
    logger.info(
        f"[CodeOutliner] '{file_path}' 구조적 압축 적용: "
        f"{len(diff_text):,}자 -> {len(compressed_text):,}자"
    )
    return compressed_text
