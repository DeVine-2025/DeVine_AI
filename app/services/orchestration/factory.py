from app.configs.settings import settings
from app.llm.factory import create_runner, parse_model_specs
from app.services.orchestration.agents.feature_agent import FeatureAgent
from app.services.orchestration.agents.insight_agent import InsightAgent
from app.services.orchestration.cost_guard import CostGuard
from app.services.orchestration.pipeline import OrchestrationPipeline


def create_pipeline() -> OrchestrationPipeline:
    _, primary_model = parse_model_specs(settings.orchestration_feature_model)[0]
    return OrchestrationPipeline(
        feature_agent=FeatureAgent(create_runner(settings.orchestration_feature_model)),
        insight_agent=InsightAgent(create_runner(settings.orchestration_insight_model)),
        cost_guard=CostGuard(primary_model, settings.orchestration_max_budget_usd),
    )
