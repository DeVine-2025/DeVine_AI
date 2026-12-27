from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


@dataclass
class RenameHistory:
    """파일 이동과 삭제 기록. 순번은 최신 커밋이 0이고 오래될수록 커진다.

    deletions의 값은 (순번, 그 뒤 같은 경로에 다른 파일이 생겼는지)이다. 같은 내용으로 되살린 삭제는 담지 않는다.
    """

    positions: Dict[str, int] = field(default_factory=dict)
    renames: Dict[str, List[Tuple[int, str]]] = field(default_factory=dict)
    deletions: Dict[str, List[Tuple[int, bool]]] = field(default_factory=dict)

    def current_path(self, path: str, commit_hash: str, valid_paths: Set[str]) -> Optional[str]:
        """그 커밋에서 다룬 파일의 현재 경로. 지금 없으면 None"""
        position = self.positions.get(commit_hash)
        if position is None:
            return path if path in valid_paths else None

        current = self._follow(path, position, valid_paths)
        if current is None or current in valid_paths:
            return current
        if path in valid_paths:
            # 옮겨진 뒤 같은 경로에 새로 생긴 다른 파일이다
            return None
        # 다른 브랜치에서 먼저 옮긴 파일을 옛 경로로 고친 경우
        return self._follow_latest(path, valid_paths)

    def _follow(self, path: str, position: int, valid_paths: Set[str]) -> Optional[str]:
        """이동을 따라간 마지막 경로. 도중에 파일이 삭제됐으면 None"""
        while True:
            moved = max((rename for rename in self.renames.get(path, []) if rename[0] < position), default=None)
            deleted = max((at for at in self._deleted_at(path, valid_paths) if at < position), default=None)
            if deleted is not None and (moved is None or deleted > moved[0]):
                return None
            if moved is None:
                return path
            position, path = moved

    def _deleted_at(self, path: str, valid_paths: Set[str]) -> List[int]:
        # 새로 만든 기록이 없는데 지금 있는 파일은 병합하면서 삭제를 되돌린 것이다
        return [at for at, replaced in self.deletions.get(path, []) if replaced or path not in valid_paths]

    def _follow_latest(self, path: str, valid_paths: Set[str]) -> Optional[str]:
        seen = set()
        while path is not None and path not in valid_paths:
            if path in seen or path not in self.renames:
                return None
            seen.add(path)
            position, moved_to = min(self.renames[path])
            path = self._follow(moved_to, position, valid_paths)
        return path
