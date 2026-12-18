from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    host: str = Field(default="0.0.0.0", alias="RATEBUDGET_HOST")
    port: int = Field(default=8080, alias="RATEBUDGET_PORT")
    admin_key: str = Field(default="rb_admin_demo_change_me", alias="RATEBUDGET_ADMIN_KEY")
    config_path: Path = Field(
        default=PROJECT_ROOT / "config" / "gateway.yaml", alias="RATEBUDGET_CONFIG"
    )
    mock_providers: bool = Field(default=True, alias="RATEBUDGET_MOCK_PROVIDERS")

    redis_url: str = Field(default="memory://", alias="REDIS_URL")

    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    openai_base_url: str = Field(default="https://api.openai.com/v1", alias="OPENAI_BASE_URL")
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    anthropic_base_url: str = Field(
        default="https://api.anthropic.com", alias="ANTHROPIC_BASE_URL"
    )
    ollama_base_url: str = Field(default="http://localhost:11434", alias="OLLAMA_BASE_URL")

    otel_service_name: str = Field(default="ratebudget", alias="OTEL_SERVICE_NAME")
    otel_exporter_otlp_endpoint: str = Field(
        default="", alias="OTEL_EXPORTER_OTLP_ENDPOINT"
    )
    otel_traces_exporter: str = Field(default="none", alias="OTEL_TRACES_EXPORTER")

    log_level: str = Field(default="INFO", alias="RATEBUDGET_LOG_LEVEL")

    @field_validator("config_path", mode="after")
    @classmethod
    def resolve_config_path(cls, value: Path) -> Path:
        if value.is_absolute():
            return value
        cwd_candidate = Path.cwd() / value
        if cwd_candidate.exists():
            return cwd_candidate
        return PROJECT_ROOT / value


@lru_cache
def get_settings() -> Settings:
    return Settings()

