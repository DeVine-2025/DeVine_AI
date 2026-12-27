import logging
from typing import Any, Dict

from app.llm.base import JsonGenerator, LlmRequest, LlmResult
from app.llm.schema_check import has_text
from app.services.orchestration.prompts.feature_prompt import get_feature_analysis_prompt
from app.services.orchestration.schemas.feature_schema import FEATURE_SCHEMA

logger = logging.getLogger(__name__)


class FeatureAgent:
    """
    Stage 1: 기능 분석 에이전트 (Fact & Code Analysis)
    Git diff, 커밋 로그, 파일 트리를 분석하여 실제 구현 기능, 기술 스택, 파일 위치를 사실 기반으로 추출합니다.
    """

    SYSTEM_INSTRUCTION = (
        "You are an expert technical code auditor. "
        "Strictly analyze only code contributions actually made by the author. "
        "Do not invent non-existent features or exaggerate contributions. "
        "Write all natural language descriptions in Korean (한국어)."
    )

    ATTEMPT_TIMEOUT_SECONDS = 75
    TOTAL_TIMEOUT_SECONDS = 90

    def __init__(self, llm: JsonGenerator):
        self._llm = llm

    @staticmethod
    def has_content(data: Dict[str, Any]) -> bool:
        infra = data["infraAndDevOps"]
        return (
            has_text([data["implementedFeatures"], data["keyImplementations"], data["codeInsights"]])
            or (infra["hasInfraWork"] and has_text(infra))
        )

    async def analyze(
        self,
        repo_url: str,
        author_name: str,
        total_commits: int,
        user_commits: int,
        contribution_ratio: float,
        tech_stack: str,
        tree_structure: str,
        lines_added: int,
        lines_deleted: int,
        files_modified: int,
        commit_messages: str,
        file_changes: str,
        other_contributors: str,
        available_techstacks: list = None,
        change_metadata: str = "",
        infra_changes: str = "",
        author_work: str = "",
    ) -> LlmResult:
        """
        Stage 1 분석 실행
        """
        prompt = get_feature_analysis_prompt(
            repo_url=repo_url,
            author_name=author_name,
            total_commits=total_commits,
            user_commits=user_commits,
            contribution_ratio=contribution_ratio,
            tech_stack=tech_stack,
            tree_structure=tree_structure,
            lines_added=lines_added,
            lines_deleted=lines_deleted,
            files_modified=files_modified,
            commit_messages=commit_messages,
            file_changes=file_changes,
            other_contributors=other_contributors,
            change_metadata=change_metadata,
            infra_changes=infra_changes,
            author_work=author_work,
            available_techstacks=available_techstacks,
        )

        logger.info("[FeatureAgent] Stage 1 분석 시작")
        result = await self._llm.generate_json(LlmRequest(
            name="feature_analysis",
            system=self.SYSTEM_INSTRUCTION,
            prompt=prompt,
            schema=FEATURE_SCHEMA,
            attempt_timeout=self.ATTEMPT_TIMEOUT_SECONDS,
            total_timeout=self.TOTAL_TIMEOUT_SECONDS,
            has_content=self.has_content,
        ))
        logger.info(
            f"[FeatureAgent] Stage 1 완료 ({result.model}) - 입력: {result.usage.input_tokens}, "
            f"출력: {result.usage.output_tokens}"
        )
        return result
