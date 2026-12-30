import pytest
from pydantic import ValidationError

from agent_api.settings import Settings


def test_env_overrides_dotenv(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("DEFAULT_MODEL=openai:gpt-5-mini\nMAX_QUESTION_CHARS=100\n")
    monkeypatch.setenv("DEFAULT_MODEL", "google_genai:gemini-2.5-flash")
    settings = Settings(_env_file=env_file)
    assert settings.default_model == "google_genai:gemini-2.5-flash"
    assert settings.max_question_chars == 100


def test_spaced_dotenv_keys_are_read(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("OPENAI_API_KEY =sk-spaced\n")
    assert Settings(_env_file=env_file).openai_api_key.get_secret_value() == "sk-spaced"


def test_invalid_integer_names_the_setting(monkeypatch):
    monkeypatch.setenv("MAX_QUESTION_CHARS", "abc")
    with pytest.raises(ValidationError) as info:
        Settings(_env_file=None)
    assert "max_question_chars" in str(info.value)


def test_negative_rate_limit_is_rejected():
    with pytest.raises(ValidationError, match="chat_rate_limit_per_minute"):
        Settings(_env_file=None, chat_rate_limit_per_minute=-1)


def test_comma_separated_lists(monkeypatch):
    monkeypatch.setenv("API_KEYS", "old-key, new-key")
    monkeypatch.setenv("CORS_ORIGINS", "http://a.example,http://b.example")
    monkeypatch.setenv("ALLOWED_MODELS", "openai:gpt-5-mini")
    s = Settings(_env_file=None)
    assert [k.get_secret_value() for k in s.api_keys] == ["old-key", "new-key"]
    assert s.cors_origins == ["http://a.example", "http://b.example"]
    assert s.allowed_models == ["openai:gpt-5-mini"]


def test_secrets_not_in_repr():
    s = Settings(_env_file=None, api_keys=["api-secret"], openai_api_key="sk-secret")
    assert "api-secret" not in repr(s)
    assert "sk-secret" not in repr(s)
    assert "api-secret" not in str(s.model_dump())
