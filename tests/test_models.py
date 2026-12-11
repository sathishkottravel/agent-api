import asyncio
import json

import httpx
import pytest

from conftest import HEADERS, make_settings
from agent_api.models import (
    Finish,
    ModelError,
    ModelRegistry,
    classify,
    normalize_finish_reason,
    raw_finish_reason,
    text_of,
)

# ---- registry -------------------------------------------------------------------------------


def test_default_model_missing_key_fails_naming_key():
    registry = ModelRegistry(make_settings(default_model="openai:gpt-5-mini", openai_api_key=None))
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        registry.validate_startup()


def test_default_model_not_allowed_fails():
    registry = ModelRegistry(make_settings(default_model="openai:gpt-4-turbo", openai_api_key="sk"))
    with pytest.raises(RuntimeError, match="ALLOWED_MODELS"):
        registry.validate_startup()


def test_echo_only_when_enabled():
    assert "echo:default" in ModelRegistry(make_settings()).allowed
    disabled = ModelRegistry(make_settings(enable_echo_model=False, default_model="openai:gpt-5-mini", openai_api_key="sk"))
    assert "echo:default" not in disabled.allowed
    with pytest.raises(ModelError):
        disabled.resolve("echo:default")


def test_resolve():
    registry = ModelRegistry(make_settings(google_api_key="g"))
    assert registry.resolve(None) == "echo:default"
    assert registry.resolve("google_genai:gemini-2.5-flash") == "google_genai:gemini-2.5-flash"
    with pytest.raises(ModelError, match="not allowed"):
        registry.resolve("openai:gpt-4-turbo-expensive")
    with pytest.raises(ModelError, match="not configured"):
        registry.resolve("openai:gpt-5-mini")


def test_chat_model_is_cached_with_bounds():
    calls = []

    def factory(name, **kwargs):
        calls.append((name, kwargs))
        return object()

    registry = ModelRegistry(make_settings(anthropic_api_key="ak", max_output_tokens=99, model_timeout_seconds=7), factory)
    first = registry.chat_model("anthropic:claude-sonnet-5-5")
    assert registry.chat_model("anthropic:claude-sonnet-5-5") is first
    assert calls == [
        (
            "claude-sonnet-5-5",
            {"model_provider": "anthropic", "api_key": "ak", "max_tokens": 99, "timeout": 7, "max_retries": 1},
        )
    ]


# ---- streaming ------------------------------------------------------------------------------


async def collect(registry, model_id, messages):
    return [item async for item in registry.stream_reply(model_id, messages)]


async def test_echo_is_deterministic_and_chunked():
    registry = ModelRegistry(make_settings(echo_delay_ms=1))
    messages = [("system", "s"), ("user", "old"), ("assistant", "a"), ("user", "What are their skills?")]
    first = await collect(registry, "echo:default", messages)
    assert first == await collect(registry, "echo:default", messages)
    *pieces, finish = first
    assert finish == Finish("stop")
    assert len(pieces) > 1
    assert "".join(pieces) == "You asked: What are their skills?"


class Chunk:
    def __init__(self, content, metadata=None):
        self.content = content
        self.response_metadata = metadata or {}


class StubModel:
    def __init__(self, chunks):
        self.chunks = chunks
        self.received = None

    async def astream(self, messages):
        self.received = messages
        for chunk in self.chunks:
            yield chunk


@pytest.mark.parametrize(
    ("provider", "chunks", "expected"),
    [
        ("openai", [Chunk("Hel"), Chunk("lo"), Chunk("", {"finish_reason": "length"})], "length"),
        ("openai", [Chunk("Hello"), Chunk("", {"finish_reason": "stop"})], "stop"),
        (
            "anthropic",
            [Chunk([{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "Hel", "index": 0}]), Chunk([{"type": "text", "text": "lo"}]), Chunk([], {"stop_reason": "max_tokens"})],
            "length",
        ),
        ("google_genai", [Chunk("Hello", {"finish_reason": "MAX_TOKENS"})], "length"),
        ("google_genai", [Chunk(["Hel", "lo"], {"finish_reason": "STOP"})], "stop"),
    ],
)
async def test_provider_chunk_shapes(provider, chunks, expected):
    model_id = {"openai": "openai:gpt-5-mini", "anthropic": "anthropic:claude-sonnet-5-5", "google_genai": "google_genai:gemini-2.5-flash"}[provider]
    stub = StubModel(chunks)
    registry = ModelRegistry(make_settings(openai_api_key="o", anthropic_api_key="a", google_api_key="g"), lambda *a, **k: stub)
    items = await collect(registry, model_id, [("system", "s"), ("user", "q")])
    assert "".join(i for i in items if isinstance(i, str)) == "Hello"
    assert items[-1] == Finish(expected)
    assert [type(m).__name__ for m in stub.received] == ["SystemMessage", "HumanMessage"]


def test_chunk_helpers():
    assert text_of("x") == "x"
    assert text_of([{"type": "text", "text": "a"}, {"type": "tool_use"}, "b"]) == "ab"
    assert text_of(None) == ""
    assert raw_finish_reason(None) is None
    assert normalize_finish_reason(None) == "stop"

    class GeminiEnum:
        name = "MAX_TOKENS"

    assert normalize_finish_reason(GeminiEnum()) == "length"


# ---- classify -------------------------------------------------------------------------------


class StatusError(Exception):
    def __init__(self, status_code):
        super().__init__("secret prompt text sk-123")
        self.status_code = status_code


class ResourceExhausted(Exception):
    pass


class ServiceUnavailable(Exception):
    pass


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (StatusError(429), "rate_limited"),
        (ResourceExhausted("quota"), "rate_limited"),
        (StatusError(503), "unavailable"),
        (ServiceUnavailable(), "unavailable"),
        (ConnectionResetError(), "unavailable"),
        (TimeoutError(), "timeout"),
        (asyncio.TimeoutError(), "timeout"),
        (httpx.ReadTimeout("t"), "timeout"),
        (ValueError("boom sk-123"), "internal"),
        (StatusError(400), "internal"),
    ],
)
def test_classify(exc, code):
    got_code, message = classify(exc)
    assert got_code == code
    assert message == type(exc).__name__
    assert "sk-123" not in message and "Traceback" not in message


# ---- /models --------------------------------------------------------------------------------


async def test_models_lists_only_configured(app_factory):
    app = app_factory(
        enable_echo_model=False,
        default_model="google_genai:gemini-2.5-flash",
        google_api_key="g-secret",
        anthropic_api_key="a-secret",
        openai_api_key=None,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/models", headers=HEADERS)
    assert r.status_code == 200
    assert r.json() == {
        "default": "google_genai:gemini-2.5-flash",
        "models": [
            {"id": "google_genai:gemini-2.5-flash", "default": True},
            {"id": "anthropic:claude-sonnet-5-5", "default": False},
        ],
    }
    assert "secret" not in r.text


async def test_no_key_in_public_responses(app_factory):
    app = app_factory(google_api_key="g-secret-value")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        for path in ("/healthz", "/openapi.json", "/docs"):
            r = await c.get(path)
            assert "g-secret-value" not in r.text and "g-secret-value" not in json.dumps(dict(r.headers))
