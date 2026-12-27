import time
import logging
from typing import Dict, Any, Collection, Iterable, List, Set, Optional
from dataclasses import dataclass, field

from app.errors.exceptions import AnalysisException
from app.llm.base import LlmUsage
from app.services.orchestration.agents.feature_agent import FeatureAgent
from app.services.orchestration.agents.insight_agent import InsightAgent
from app.services.orchestration.cost_guard import CostGuard
from app.services.orchestration.report_assembler import assemble_report
from app.services.orchestration.validators.infra_filter import drop_unsupported_infra
from app.services.orchestration.validators.path_validator import PathValidator
from app.services.orchestration.validators.techstack_filter import filter_techstacks
from app.utils.work_summary import summarize_directories

logger = logging.getLogger(__name__)


@dataclass
class OrchestrationMetrics:
    total_elapsed_sec: float = 0.0
    stage1_elapsed_sec: float = 0.0
    stage2_elapsed_sec: float = 0.0
    stage1_model: str = ""
    stage2_model: str = ""
    stage1_usage: LlmUsage = LlmUsage()
    stage2_usage: LlmUsage = LlmUsage()
    total_tokens: int = 0
    path_stats: Dict[str, int] = field(default_factory=dict)


@dataclass
class OrchestrationResult:
    report: Dict[str, Any]
    metrics: OrchestrationMetrics


class OrchestrationPipeline:
    """
    2-Stage Sequential Chaining + Deterministic Guardrail Pipeline
    Stage 1: FeatureAgent (Fact & Code extraction)
      ↓
    Guardrail: PathValidator (Deterministic zero-token verification)
      ↓
    Stage 2: InsightAgent (Evaluation & Synthesis)
      ↓
    Assembler (Final report synthesis compatible with Spring Backend)
    """

    def __init__(self, feature_agent: FeatureAgent, insight_agent: InsightAgent, cost_guard: CostGuard):
        self.feature_agent = feature_agent
        self.insight_agent = insight_agent
        self.cost_guard = cost_guard

    async def execute(
        self,
        repo_url: str,
        author_name: str,
        total_commits: int,
        user_commits: int,
        contribution_ratio: float,
        tech_stack: str,
        tree_structure: str,
        valid_paths: Set[str],
        author_paths: Set[str],
        lines_added: int,
        lines_deleted: int,
        files_modified: int,
        commit_messages: str,
        file_changes: str,
        other_contributors: str,
        total_files: int,
        total_lines: int,
        development_period: str,
        available_techstacks: Optional[List[str]] = None,
        change_metadata: str = "",
        infra_changes: str = "",
        author_work: str = "",
        is_large_scale: bool = False,
        touched_paths: Iterable[str] = (),
        own_containers: Collection[str] = (),
    ) -> OrchestrationResult:
        start_time = time.time()
        metrics = OrchestrationMetrics()

        logger.info(f"=== [OrchestrationPipeline] 파이프라인 시작 (Repo: {repo_url}, Author: {author_name}) ===")

        self.cost_guard.check(sum(map(len, (
            tech_stack, tree_structure, commit_messages, file_changes,
            infra_changes, change_metadata, other_contributors, author_work,
        ))))

        # -------------------------------------------------------------
        # Stage 1: Feature Agent (Fact-finding & Code locations)
        # -------------------------------------------------------------
        stage1_start = time.time()
        stage1 = await self.feature_agent.analyze(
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
            available_techstacks=available_techstacks,
            change_metadata=change_metadata,
            infra_changes=infra_changes,
            author_work=author_work,
        )
        metrics.stage1_elapsed_sec = round(time.time() - stage1_start, 2)
        metrics.stage1_model = stage1.model
        metrics.stage1_usage = stage1.usage

        # -------------------------------------------------------------
        # Guardrail: Deterministic Path Validation
        # -------------------------------------------------------------
        validator = PathValidator(valid_paths=valid_paths, author_paths=author_paths, touched_paths=touched_paths)
        validated_stage1, path_stats = validator.validate_feature_analysis(
            feature_result=stage1.data
        )
        metrics.path_stats = path_stats
        logger.info(f"[OrchestrationPipeline] 가드레일 완료: {path_stats}")
        validated_stage1["techstacks"] = filter_techstacks(validated_stage1.get("techstacks", []), available_techstacks)
        validated_stage1 = drop_unsupported_infra(validated_stage1, infra_changes, own_containers)
        if not FeatureAgent.has_content(validated_stage1):
            raise AnalysisException("본인 코드에 근거한 기여 내용을 찾지 못했습니다")
        validated_stage1["migrationMeta"] = {
            **validated_stage1.get("migrationMeta", {}),
            "totalFilesModified": files_modified,
            "isLargeScale": is_large_scale,
        }

        # -------------------------------------------------------------
        # Stage 2: Insight Agent (Evaluation & High-level insights)
        # -------------------------------------------------------------
        stage2_start = time.time()
        stage2 = await self.insight_agent.analyze(
            repo_url=repo_url,
            author_name=author_name,
            total_files=total_files,
            total_lines=total_lines,
            development_period=development_period,
            verified_feature_result=validated_stage1,
            tech_stack=tech_stack,
            directory_summary=summarize_directories(valid_paths),
        )
        metrics.stage2_elapsed_sec = round(time.time() - stage2_start, 2)
        metrics.stage2_model = stage2.model
        metrics.stage2_usage = stage2.usage

        # -------------------------------------------------------------
        # Assembler: Merge into Spring-compatible Report Schema
        # -------------------------------------------------------------
        final_report = assemble_report(
            repo_url=repo_url,
            stage1=validated_stage1,
            stage2=stage2.data,
        )

        total_elapsed = round(time.time() - start_time, 2)
        metrics.total_elapsed_sec = total_elapsed
        metrics.total_tokens = stage1.usage.total_tokens + stage2.usage.total_tokens

        logger.info(
            f"=== [OrchestrationPipeline] 파이프라인 종료 - 총 소요: {total_elapsed}초, "
            f"총 토큰: {metrics.total_tokens}, 경로 환각 차단: {path_stats.get('removed_hallucinations', 0)}건 ==="
        )

        return OrchestrationResult(report=final_report, metrics=metrics)
