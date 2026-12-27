from typing import Iterable, List, Optional

# 백엔드가 하위 기술을 보고 직접 붙이는 상위 분류라서 AI 응답에서는 뺀다
POSITION_NAMES = {"BACKEND", "FRONTEND", "INFRA"}


def filter_techstacks(names: Iterable[str], available: Optional[Iterable[str]] = None) -> List[str]:
    """상위 분류와 선택 목록에 없는 이름을 빼고 중복을 없앤다. 선택 목록이 없으면 상위 분류만 뺀다."""
    allowed = set(available or names) - POSITION_NAMES
    return [name for name in dict.fromkeys(names) if name in allowed]
