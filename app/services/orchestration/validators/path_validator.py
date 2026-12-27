import os
import logging
from typing import Dict, Any, List, Set, Tuple

logger = logging.getLogger(__name__)

# 여러 폴더에 흔한 이름이라 파일명만으로는 같은 파일인지 알 수 없다
GENERIC_FILE_STEMS = {
    "index", "main", "app", "page", "layout", "route", "routes", "mod", "lib", "utils", "types",
    "config", "constants", "styles", "readme", "package", "dockerfile", "__init__",
}


class PathValidator:
    """
    결정론적 경로 검증기 (Deterministic Path Validator)
    LLM이 생성한 codeLocation이 실제 Git 저장소 내에 존재하는지 검증하고
    존재하지 않는 경로는 교정하거나 제거합니다.
    개인 기여 리포트이므로 본인이 내용을 고친 파일만 남깁니다.
    """

    def __init__(self, valid_paths: Set[str], author_paths: Set[str]):
        # 표준화된 경로 세트 (소문자 매핑 포함)
        self.valid_paths = {self.normalize_path(p) for p in valid_paths}
        self.author_paths = {self.normalize_path(p) for p in author_paths}
        # 파일명 -> 전체 상대경로 매핑 (경로 단축 또는 alias 복구용)
        self.filename_to_paths: Dict[str, List[str]] = {}
        for p in self.valid_paths:
            fname = os.path.basename(p)
            self.filename_to_paths.setdefault(fname, []).append(p)

    def normalize_path(self, raw_path: str) -> str:
        """경로 포맷 정규화"""
        path = raw_path.replace("\\", "/").strip()
        while path.startswith("./"):
            path = path[2:]
        return path.lstrip("/")

    def validate_and_correct_path(self, raw_path: str) -> str | None:
        """
        정확히 일치하면 그대로, 아니면 후보가 하나로 정해질 때만 교정한다.
        후보가 없거나 애매하면, 또는 본인이 고치지 않은 파일이면 None (관련 없는 파일을 붙이지 않는다)
        """
        norm = self.normalize_path(raw_path)
        matches = [norm] if norm in self.valid_paths else self._find_candidates(norm)
        if len(matches) != 1 or matches[0] not in self.author_paths:
            logger.warning(f"[PathValidator] 유효하지 않은 경로 제거: '{raw_path}' (후보 {len(matches)}개)")
            return None

        if matches[0] != norm:
            logger.info(f"[PathValidator] 경로 자동 교정: '{raw_path}' -> '{matches[0]}'")
        return matches[0]

    def _find_candidates(self, norm: str) -> List[str]:
        candidates = self.filename_to_paths.get(os.path.basename(norm), [])
        trimmed = norm.removeprefix("@/").removeprefix("~/")
        matches = (
            [c for c in candidates if c.endswith(f"/{trimmed}")]
            or [c for c in candidates if c == trimmed or ("/" in c and trimmed.endswith(f"/{c}"))]
        )
        if not matches and os.path.splitext(os.path.basename(norm))[0].lower() not in GENERIC_FILE_STEMS:
            matches = candidates
        return matches

    def validate_feature_analysis(
        self,
        feature_result: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], Dict[str, int]]:
        """
        Stage 1 결과 전체의 codeLocation 검증
        Returns: (검증 완료된 feature_result, 통계 딕셔너리)
        """
        stats = {
            "total_checked": 0,
            "valid_exact": 0,
            "corrected": 0,
            "removed_hallucinations": 0
        }

        for category in feature_result.get("implementedFeatures", []):
            for feat in category.get("features", []):
                feat["codeLocation"] = self._validate_paths(feat.get("codeLocation", []), stats)

        for insight in feature_result.get("codeInsights", []):
            insight["codeLocation"] = self._validate_paths(insight.get("codeLocation", []), stats)

        infra = feature_result.get("infraAndDevOps")
        if infra:
            infra["keyFiles"] = self._validate_paths(infra.get("keyFiles", []), stats)

        return feature_result, stats

    def _validate_paths(self, raw_paths: List[str], stats: Dict[str, int]) -> List[str]:
        validated = []
        for raw_path in raw_paths:
            stats["total_checked"] += 1
            path = self.validate_and_correct_path(raw_path)
            if path is None:
                stats["removed_hallucinations"] += 1
                continue
            stats["valid_exact" if path == self.normalize_path(raw_path) else "corrected"] += 1
            validated.append(path)
        return list(dict.fromkeys(validated))
