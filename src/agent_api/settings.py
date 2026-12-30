"""Service configuration, read from environment variables and an optional local `.env` file."""

from typing import Annotated, Any

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEFAULT_ALLOWED_MODELS = [
    "google_genai:gemini-2.5-flash",
    "openai:gpt-5-mini",
    "anthropic:claude-sonnet-5-5",
]


def _split_csv(value: Any) -> Any:
    """Turns `"a, b,,c"` into `["a", "b", "c"]`; lists pass through unchanged."""
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class Settings(BaseSettings):
    """Every setting maps to the upper-case environment variable of the same name.

    Environment variables take precedence over `.env`. Secrets are `SecretStr`, so they never
    appear in `repr()` or logs.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Access
    api_keys: Annotated[list[SecretStr], NoDecode] = []
    auth_disabled: bool = False
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:4200"]

    # Models
    default_model: str = "google_genai:gemini-2.5-flash"
    allowed_models: Annotated[list[str], NoDecode] = DEFAULT_ALLOWED_MODELS
    enable_echo_model: bool = False
    echo_delay_ms: int = 20
    google_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    max_output_tokens: int = 1024
    model_timeout_seconds: float = 60

    # Limits
    chat_rate_limit_per_minute: int = Field(default=20, ge=0)  # per API key; 0 disables
    max_history_messages: int = 20
    max_question_chars: int = 4000
    max_sources_per_chat: int = 5
    max_source_chars: int = 20000
    fetch_timeout_seconds: float = 10

    # Runtime
    keepalive_seconds: float = 15
    port: int = 8080

    @field_validator("api_keys", "cors_origins", "allowed_models", mode="before")
    @classmethod
    def _csv(cls, value: Any) -> Any:
        return _split_csv(value)

    @field_validator("google_api_key", "openai_api_key", "anthropic_api_key", mode="before")
    @classmethod
    def _empty_is_none(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value
