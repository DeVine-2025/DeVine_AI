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
from typing import List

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


def _outline(lines: List[str], context_lines: int, keep_exits: bool) -> str:
    """헤더와 시그니처를 남기고 나머지 본문은 생략된 줄 수로 바꾼다."""
    preserved: List[str] = []
    collapsed = 0
    remaining_context = 0

    for line in lines:
        is_header = line.startswith(("===", "[", "+추가:", "-삭제:"))
        is_signature = not is_header and is_signature_line(line)
        is_exit = keep_exits and line.strip().startswith(EXIT_PREFIXES)
        if not (is_header or is_signature or is_exit or remaining_context > 0):
            collapsed += 1
            continue

        if collapsed:
            preserved.append(f"... [{collapsed}줄 생략]")
            collapsed = 0
        preserved.append(line)
        if is_signature:
            remaining_context = context_lines
        elif remaining_context > 0 and not is_header:
            remaining_context -= 1

    if collapsed:
        preserved.append(f"... [{collapsed}줄 생략]")
    return "\n".join(preserved)


def compress_diff_block(
    file_path: str,
    diff_text: str,
    target_max_chars: int = 6000,
    collapse_threshold_lines: int = 15
) -> str:
    """
    단일 파일의 diff 블록이 target_max_chars를 초과할 경우,
    단순 앞에서 자르지 않고 시그니처를 보존하면서 함수 본문을 구조적으로 축약합니다.
    """
    if len(diff_text) <= target_max_chars:
        return diff_text

    lines = diff_text.splitlines()
    if len(lines) <= collapse_threshold_lines:
        return diff_text[:target_max_chars] + f"\n…({file_path} 상한 초과 생략)\n"

    compressed_text = _outline(lines, context_lines=3, keep_exits=True)
    if len(compressed_text) > target_max_chars:
        compressed_text = _outline(lines, context_lines=0, keep_exits=False)

    # 그래도 여전히 초과하면 최종 비율로 잘라내되 아웃라인 표기
    if len(compressed_text) > target_max_chars:
        keep = target_max_chars - 150
        return (
            compressed_text[:keep]
            + f"\n…({file_path} 구조 보존 후 예산 한도 도달, 총 {len(lines)}줄 중 핵심 시그니처 위주 수록)\n"
        )

    logger.info(
        f"[CodeOutliner] '{file_path}' 구조적 압축 적용: "
        f"{len(diff_text):,}자 -> {len(compressed_text):,}자"
    )
    return compressed_text
