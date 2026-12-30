from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

from agent_api.app import create_app
from agent_api.ratelimit import limiter
from agent_api.settings import Settings
from agent_api.sources import FetchedPage

KEY = "test-key"
HEADERS = {"X-API-Key": KEY}

PROFILE_HTML = """<html><head><title>Jane Doe</title>
<meta name="description" content="Senior front-end engineer"></head>
<body><h1>Jane Doe</h1><p>Angular and TypeScript.</p><script>var secret=1</script></body></html>"""


def make_settings(**overrides: Any) -> Settings:
    """Test settings: no .env, echo model as default, no provider keys, fast echo."""
    values: dict[str, Any] = {
        "_env_file": None,
        "api_keys": [KEY],
        "enable_echo_model": True,
        "default_model": "echo:default",
        "echo_delay_ms": 0,
        "google_api_key": None,
        "openai_api_key": None,
        "anthropic_api_key": None,
    }
    values.update(overrides)
    return Settings(**values)


async def fake_fetch(url: str) -> FetchedPage:
    return FetchedPage(url=url, content_type="text/html", body=PROFILE_HTML)


@pytest.fixture(autouse=True)
def reset_rate_limits() -> None:
    """The limiter is module-level, so its counters would leak between tests."""
    limiter.reset()


@pytest.fixture
def app_factory() -> Callable[..., Any]:
    def build(**overrides: Any) -> Any:
        app = create_app(make_settings(**overrides))
        app.state.fetch_page = fake_fetch
        return app

    return build


@pytest.fixture
def app(app_factory: Callable[..., Any]) -> Any:
    return app_factory()


@pytest.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


def chat_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "protocolVersion": 1,
        "conversationId": "conv-1",
        "question": "What are their skills?",
        "sourceIds": [],
        "history": [],
        "attempt": 1,
    }
    body.update(overrides)
    return body


def parse_events(text: str) -> list[dict[str, Any] | str]:
    """SSE body -> list of JSON events, with `: ping` comments kept as the string "ping"."""
    import json

    events: list[dict[str, Any] | str] = []
    for block in text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        if block.startswith(":"):
            events.append("ping")
        elif block.startswith("data: "):
            events.append(json.loads(block[len("data: ") :]))
    return events
