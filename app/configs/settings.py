from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Gemini (Report Generation)
    gemini_api_key: str
    temp_dir: str = "./temp"

    # OpenAI (Embedding)
    openai_api_key: str
    embedding_model: str = "text-embedding-3-small"
    embedding_dimension: int = 1536

    # Discord Webhook
    discord_webhook_url: str = ""

    # Internal API Key (Backend callback auth)
    internal_api_key: str = ""

    # Claude (Report Generation, optional)
    anthropic_api_key: str = ""

    # Report orchestration: "provider:model", comma separated in fallback order
    use_orchestration: bool = True
    orchestration_feature_model: str = "gemini:gemini-3.5-flash-lite,openai:gpt-6-luna"
    orchestration_insight_model: str = "gemini:gemini-3.5-flash-lite,openai:gpt-6-luna"
    orchestration_switch_after_seconds: float = 25
    orchestration_max_budget_usd: float = 0.08

    # Logging
    log_level: str = "INFO"
    log_dir: str = "./logs"
    debug: bool = False

    class Config:
        env_file = ".env"


settings = Settings()
