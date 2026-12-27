import os
import logging
from typing import Dict, Any, Iterable, List, Set, Tuple

from app.services.orchestration.validators.infra_filter import no_infra_work

logger = logging.getLogger(__name__)

# 여러 폴더에 흔한 이름이라 파일명만으로는 같은 파일인지 알 수 없다
GENERIC_FILE_STEMS = {
    "index", "main", "app", "page", "layout", "route", "routes", "mod", "lib", "utils", "types",
    "config", "constants", "styles", "readme", "package", "dockerfile", "__init__",
}

MAX_KEY_IMPLEMENTATIONS = 3
MAX_IMPLEMENTED = 4


class PathValidator:
    """
    결정론적 경로 검증기 (Deterministic Path Validator)
    LLM이 생성한 codeLocation이 실제 Git 저장소 내에 존재하는지 검증하고
    존재하지 않는 경로는 교정하거나 제거합니다.
    개인 기여 리포트이므로 본인이 내용을 고친 파일만 남기고, 팀원 파일만 근거로 든 항목은 뺍니다.
    """

    def __init__(self, valid_paths: Set[str], author_paths: Set[str], touched_paths: Iterable[str] = ()):
        """touched_paths: 본인 커밋에 나온 모든 경로. 지금은 없거나 팀원 파일로 바뀐 경로도 들어 있다."""
        # 표준화된 경로 세트 (소문자 매핑 포함)
        self.valid_paths = {self.normalize_path(p) for p in valid_paths}
        self.author_paths = {self.normalize_path(p) for p in author_paths}
        self.touched_paths = {self.normalize_path(p) for p in touched_paths}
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
        matches = self._matches(norm)
        if len(matches) != 1 or matches[0] not in self.author_paths:
            logger.warning(f"[PathValidator] 유효하지 않은 경로 제거: '{raw_path}' (후보 {len(matches)}개)")
            return None

        if matches[0] != norm:
            logger.info(f"[PathValidator] 경로 자동 교정: '{raw_path}' -> '{matches[0]}'")
        return matches[0]

    def _matches(self, norm: str) -> List[str]:
        return [norm] if norm in self.valid_paths else self._find_candidates(norm)

    def _is_teammates_work(self, raw_paths: List[str]) -> bool:
        """팀원 파일이 근거에 있고, 본인이 다룬 파일은 하나도 없는지. 없는 경로는 판단에 넣지 않는다."""
        return any(self._matches(self.normalize_path(path)) for path in raw_paths) and not self._is_own_work(raw_paths)

    def _is_own_work(self, raw_paths: List[str]) -> bool:
        """본인이 지금이나 예전에 다룬 파일이 근거에 하나라도 있는지"""
        own_paths = self.touched_paths | self.author_paths
        norms = map(self.normalize_path, raw_paths)
        return any(not own_paths.isdisjoint({norm, *self._matches(norm)}) for norm in norms)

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
        Stage 1 결과 전체의 codeLocation 검증. 팀원 파일만 근거로 든 항목은 제거
        Returns: (검증 완료된 feature_result, 통계 딕셔너리)
        """
        stats = {
            "total_checked": 0,
            "valid_exact": 0,
            "corrected": 0,
            "removed_hallucinations": 0,
            "removed_claims": 0
        }

        categories = feature_result.get("implementedFeatures", [])
        own_features = [
            (category.get("category", ""), feat)
            for category in categories for feat in category.get("features", [])
            if self._is_own_work(feat.get("codeLocation", []))
        ]
        for category in categories:
            category["features"] = self._validate_items(category.get("features", []), stats)
        feature_result["implementedFeatures"] = [category for category in categories if category["features"]]
        feature_result["codeInsights"] = self._validate_items(feature_result.get("codeInsights", []), stats)

        infra = feature_result.get("infraAndDevOps")
        if infra:
            raw_paths = infra.get("keyFiles", [])
            infra["keyFiles"] = self._validate_paths(raw_paths, stats)
            if self._is_teammates_work(raw_paths):
                stats["removed_claims"] += 1
                feature_result["infraAndDevOps"] = no_infra_work()

        if stats["removed_claims"]:
            self._rebuild_summaries(feature_result, own_features)
        return feature_result, stats

    def _validate_items(self, items: List[Dict[str, Any]], stats: Dict[str, int]) -> List[Dict[str, Any]]:
        kept = []
        for item in items:
            raw_paths = item.get("codeLocation", [])
            item["codeLocation"] = self._validate_paths(raw_paths, stats)
            if self._is_teammates_work(raw_paths):
                stats["removed_claims"] += 1
                continue
            kept.append(item)
        return kept

    @staticmethod
    def _rebuild_summaries(feature_result: Dict[str, Any], own_features: List[Tuple[str, Dict[str, Any]]]) -> None:
        """핵심 구현과 구현 요약에는 근거 경로가 없어 팀원 작업이 섞였는지 알 수 없으므로, 본인 근거가 있는 기능으로 다시 만든다."""
        feature_result["keyImplementations"] = [
            {"title": feat["name"], "description": " ".join(feat["implementation"]), "capabilities": [category]}
            for category, feat in own_features[:MAX_KEY_IMPLEMENTATIONS]
        ]
        summary = feature_result.setdefault("projectSummary", {})
        summary["implemented"] = [feat["name"] for _, feat in own_features[:MAX_IMPLEMENTED]]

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
