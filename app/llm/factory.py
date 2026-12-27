from functools import lru_cache
from typing import List, Tuple

from app.configs.settings import settings
from app.llm.base import LlmClient
from app.llm.errors import LlmConfigError
from app.llm.runner import LlmRunner
from app.utils.webhook import discord_send_message

DEFAULT_PROVIDER = "gemini"


def parse_model_specs(value: str) -> List[Tuple[str, str]]:
    """'gemini:모델,claude:모델' 형식을 우선순위 목록으로 바꾼다. provider가 없으면 gemini로 본다."""
    specs = []
    for raw in filter(None, (part.strip() for part in value.split(","))):
        provider, separator, model = raw.partition(":")
        specs.append((provider.strip().lower(), model.strip()) if separator else (DEFAULT_PROVIDER, raw))
    if not specs or any(not model for _, model in specs):
        raise LlmConfigError(f"LLM 모델 설정이 올바르지 않습니다: '{value}'")
    return specs


@lru_cache(maxsize=None)
def create_client(provider: str, model: str) -> LlmClient:
    if provider == "gemini":
        from app.llm.gemini_client import GeminiClient
        return GeminiClient(model, _require_key("GEMINI_API_KEY", settings.gemini_api_key))
    if provider == "claude":
        from app.llm.claude_client import ClaudeClient
        return ClaudeClient(model, _require_key("ANTHROPIC_API_KEY", settings.anthropic_api_key))
    if provider == "openai":
        from app.llm.openai_client import OpenAiClient
        return OpenAiClient(model, _require_key("OPENAI_API_KEY", settings.openai_api_key))
    raise LlmConfigError(f"지원하지 않는 LLM provider입니다: '{provider}'")


def create_runner(value: str) -> LlmRunner:
    clients = [create_client(provider, model) for provider, model in parse_model_specs(value)]
    return LlmRunner(
        clients,
        notify=discord_send_message,
        switch_after=settings.orchestration_switch_after_seconds,
    )


def _require_key(name: str, value: str) -> str:
    if not value:
        raise LlmConfigError(f"{name}가 설정되지 않았습니다")
    return value
