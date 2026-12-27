from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


@dataclass
class RenameHistory:
    """파일 이동 기록. 순번은 최신 커밋이 0이고 오래될수록 커진다."""

    positions: Dict[str, int] = field(default_factory=dict)
    renames: Dict[str, List[Tuple[int, str]]] = field(default_factory=dict)

    def current_path(self, path: str, commit_hash: str, valid_paths: Set[str]) -> Optional[str]:
        """그 커밋에서 다룬 파일의 현재 경로. 지금 없으면 None"""
        position = self.positions.get(commit_hash)
        if position is None:
            return path if path in valid_paths else None

        current = self._follow(path, position)
        if current in valid_paths:
            return current
        if path in valid_paths:
            # 옮겨진 뒤 같은 경로에 새로 생긴 다른 파일이다
            return None
        # 다른 브랜치에서 먼저 옮긴 파일을 옛 경로로 고친 경우
        return self._follow_latest(path, valid_paths)

    def _follow(self, path: str, position: int) -> str:
        while True:
            newer = [rename for rename in self.renames.get(path, []) if rename[0] < position]
            if not newer:
                return path
            position, path = max(newer)

    def _follow_latest(self, path: str, valid_paths: Set[str]) -> Optional[str]:
        seen = set()
        while path not in valid_paths:
            if path in seen or path not in self.renames:
                return None
            seen.add(path)
            path = min(self.renames[path])[1]
        return path
