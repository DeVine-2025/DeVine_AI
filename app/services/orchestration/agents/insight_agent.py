import logging
from typing import Any, Dict

from app.llm.base import JsonGenerator, LlmRequest, LlmResult
from app.llm.schema_check import has_text
from app.services.orchestration.prompts.insight_prompt import get_insight_analysis_prompt
from app.services.orchestration.schemas.insight_schema import INSIGHT_SCHEMA

logger = logging.getLogger(__name__)


class InsightAgent:
    """
    Stage 2: 인사이트 생성 에이전트 (Evaluation & Synthesis)
    Stage 1에서 검증된 정제된 기능 목록과 코드 인사이트만을 바탕으로
    개발자 평가, 프로젝트 개요, 개선점 및 향후 단계를 도출합니다.
    """

    SYSTEM_INSTRUCTION = (
        "You are an executive engineering manager and principal tech evaluator. "
        "Provide insightful, professional evaluation grounded in verified implementation facts. "
        "Write all natural language descriptions in Korean (한국어)."
    )

    ATTEMPT_TIMEOUT_SECONDS = 45
    TOTAL_TIMEOUT_SECONDS = 70

    def __init__(self, llm: JsonGenerator):
        self._llm = llm

    @staticmethod
    def has_content(data: Dict[str, Any]) -> bool:
        """요약은 리포트 첫 화면과 임베딩에 쓰여서 반드시 있어야 한다."""
        return has_text(data["overview"]["summary"])

    async def analyze(
        self,
        repo_url: str,
        author_name: str,
        total_files: int,
        total_lines: int,
        development_period: str,
        verified_feature_result: dict,
        tech_stack: str = "",
        directory_summary: str = "",
    ) -> LlmResult:
        """
        Stage 2 분석 실행
        """
        # Stage 1에서 검증된 데이터를 읽기 쉬운 요약 문자열로 포맷팅
        author_techstacks = ", ".join(verified_feature_result.get("techstacks", []))

        key_impls = verified_feature_result.get("keyImplementations", [])
        key_impls_str = "\n".join([
            f"- {item.get('title')}: {item.get('description')} (역량: {', '.join(item.get('capabilities', []))})"
            for item in key_impls
        ])

        categories = verified_feature_result.get("implementedFeatures", [])
        cat_lines = []
        for cat in categories:
            cat_lines.append(f"[{cat.get('category')}]")
            for f in cat.get("features", []):
                locs = ", ".join(f.get("codeLocation", []))
                cat_lines.append(f"  * {f.get('name')}: {'; '.join(f.get('implementation', []))}{f' (위치: {locs})' if locs else ''}")
        verified_features_str = "\n".join(cat_lines)

        insight_lines = []
        for insight in verified_feature_result.get("codeInsights", []):
            locs = ", ".join(insight.get("codeLocation", []))
            insight_lines.append(f"- {insight.get('title')}: {'; '.join(insight.get('points', []))}{f' (위치: {locs})' if locs else ''}")

        proj_summary = verified_feature_result.get("projectSummary", {})
        impl_summary = "\n".join([f"- {x}" for x in proj_summary.get("implemented", [])])
        not_impl_summary = "\n".join([f"- {x}" for x in proj_summary.get("notImplemented", [])])

        # v3 메타데이터 및 인프라 요약 추출
        migration_meta = verified_feature_result.get("migrationMeta", {})
        migration_str = ""
        if migration_meta:
            migration_str = (
                f"- 총 수정 파일: {migration_meta.get('totalFilesModified', 0)}개\n"
                f"- 다수 파일 일괄 변경: {'예' if migration_meta.get('isLargeScale') else '아니요'}\n"
                f"- 범위 맥락: {migration_meta.get('scopeDescription', '')}"
            )

        infra_work = verified_feature_result.get("infraAndDevOps", {})
        infra_str = ""
        if infra_work and infra_work.get("hasInfraWork"):
            techs = ", ".join(infra_work.get("technologies", []))
            files = ", ".join(infra_work.get("keyFiles", []))
            infra_str = (
                f"- 인프라 기술: {techs}\n"
                f"- 핵심 기여: {infra_work.get('summary', '')}\n"
                f"- 관련 설정 파일: {files}"
            )

        prompt = get_insight_analysis_prompt(
            repo_url=repo_url,
            author_name=author_name,
            total_files=total_files,
            total_lines=total_lines,
            development_period=development_period,
            author_techstacks=author_techstacks,
            key_implementations_summary=key_impls_str,
            verified_features_summary=verified_features_str,
            code_insights_summary="\n".join(insight_lines),
            project_tech_stack=tech_stack,
            directory_summary=directory_summary,
            implemented_summary=impl_summary,
            not_implemented_summary=not_impl_summary,
            migration_metadata_summary=migration_str,
            infra_contributions_summary=infra_str,
        )

        logger.info("[InsightAgent] Stage 2 분석 시작")
        result = await self._llm.generate_json(LlmRequest(
            name="insight_analysis",
            system=self.SYSTEM_INSTRUCTION,
            prompt=prompt,
            schema=INSIGHT_SCHEMA,
            attempt_timeout=self.ATTEMPT_TIMEOUT_SECONDS,
            total_timeout=self.TOTAL_TIMEOUT_SECONDS,
            has_content=self.has_content,
        ))
        logger.info(
            f"[InsightAgent] Stage 2 완료 ({result.model}) - 입력: {result.usage.input_tokens}, "
            f"출력: {result.usage.output_tokens}"
        )
        return result
