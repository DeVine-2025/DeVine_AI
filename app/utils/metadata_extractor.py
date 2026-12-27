"""
Metadata Extractor (전체 변경 규모 및 마이그레이션 메타데이터 추출기)

경로 상한선(15~25개)으로 인해 대규모 전사적 리팩토링이나 마이그레이션(100개 이상 파일 수정)의
양적 스케일이 축소되어 보이는 문제를 방지하기 위해 통계 메타데이터를 정밀 집계합니다.
"""

import os
from collections import Counter
from typing import Dict, Any

LARGE_SCALE_FILES_PER_COMMIT = 30


def extract_change_metadata(
    files: Dict[str, Any],
    stats: Dict[str, Any] = None
) -> Dict[str, Any]:
    """
    수정된 파일 목록으로부터 디렉토리 분포, 확장자 분포, 마이그레이션 징후 등을 집계합니다.
    """
    total_files = len(files)
    if total_files == 0:
        return {
            "total_modified_files": 0,
            "is_large_scale_refactoring": False,
            "directory_distribution": {},
            "extension_distribution": {},
            "summary_text": "수정된 파일 없음"
        }

    dir_counter = Counter()
    ext_counter = Counter()

    for path in files.keys():
        normalized = path.replace("\\", "/")
        parts = normalized.split("/")
        if len(parts) > 1:
            # 상위 2단계 디렉토리 (예: src/components, app/services)
            top_dir = "/".join(parts[:-1][:2])
        else:
            top_dir = "root"
        dir_counter[top_dir] += 1

        ext = os.path.splitext(normalized)[1].lower() or "no-ext"
        ext_counter[ext] += 1

    top_dirs = dir_counter.most_common(5)
    top_exts = ext_counter.most_common(5)

    # 새 파일을 많이 추가한 것과 구분하려고, 한 커밋에서 고치거나 옮기거나 지운 기존 파일 수로 판정한다.
    # 변경 내용은 보지 않으므로 리팩토링이라는 뜻은 아니다
    restructured_files = (stats or {}).get("maxRestructuredFiles", 0)
    is_large_scale = restructured_files >= LARGE_SCALE_FILES_PER_COMMIT

    # 포맷팅 텍스트 생성
    dir_summary = ", ".join([f"`{d}`: {cnt}개({cnt/total_files*100:.0f}%)" for d, cnt in top_dirs])
    ext_summary = ", ".join([f"`{ext}`: {cnt}개" for ext, cnt in top_exts])

    lines = [
        f"- **총 수정 파일 수**: {total_files}개 (핵심 대표 경로 15~25개 심층 분석)",
        f"- **주요 변경 디렉터리**: {dir_summary}",
        f"- **주요 확장자 분포**: {ext_summary}",
        f"- **다수 파일 일괄 변경**: {'예' if is_large_scale else '아니요'} "
        f"(한 커밋에서 수정, 이동, 삭제한 기존 파일 최대 {restructured_files}개)",
    ]

    summary_text = "\n".join(lines)

    return {
        "total_modified_files": total_files,
        "is_large_scale_refactoring": is_large_scale,
        "top_directories": top_dirs,
        "top_extensions": top_exts,
        "directory_distribution": dict(dir_counter),
        "extension_distribution": dict(ext_counter),
        "summary_text": summary_text,
    }
