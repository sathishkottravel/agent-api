import logging

import httpx
import pytest

from conftest import HEADERS, chat_body, make_settings
from agent_api.app import create_app

PROTECTED = [("GET", "/models"), ("GET", "/sources/src_x"), ("POST", "/chat"), ("POST", "/sources")]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
async def test_missing_key_is_401(client, method, path):
    r = await client.request(method, path, json=chat_body())
    assert r.status_code == 401
    assert r.json() == {"detail": "invalid or missing API key"}


async def test_wrong_key_is_401_and_no_model_called(app, client, monkeypatch):
    called = False

    async def spy(*args, **kwargs):
        nonlocal called
        called = True
        yield "x"

    monkeypatch.setattr(app.state.registry, "stream_reply", spy)
    r = await client.post("/chat", json=chat_body(), headers={"X-API-Key": "nope"})
    assert r.status_code == 401
    assert not called


async def test_valid_key(client):
    r = await client.post("/chat", json=chat_body(), headers=HEADERS)
    assert r.status_code == 200


@pytest.mark.parametrize("key", ["old-key", "new-key"])
async def test_rotated_keys(app_factory, key):
    app = app_factory(api_keys=["old-key", "new-key"])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/models", headers={"X-API-Key": key})).status_code == 200
        assert (await c.get("/models", headers={"X-API-Key": "old-key-2"})).status_code == 401


async def test_auth_disabled(app_factory, caplog):
    caplog.set_level(logging.WARNING)
    app = app_factory(api_keys=[], auth_disabled=True)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            assert (await c.get("/models")).status_code == 200
    assert "AUTH_DISABLED" in caplog.text


async def test_startup_fails_without_keys():
    app = create_app(make_settings(api_keys=[]))
    with pytest.raises(RuntimeError, match="API_KEYS"):
        async with app.router.lifespan_context(app):
            pass


@pytest.mark.parametrize("path", ["/docs", "/openapi.json"])
async def test_docs_are_public(client, path):
    assert (await client.get(path)).status_code == 200


async def test_openapi_declares_security_on_protected_operations(client):
    spec = (await client.get("/openapi.json")).json()
    schemes = spec["components"]["securitySchemes"]
    assert schemes["APIKeyHeader"] == {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
        "description": "One of the keys configured in `API_KEYS`.",
    }
    for path, method in [("/models", "get"), ("/sources", "post"), ("/sources/{sourceId}", "get"), ("/chat", "post")]:
        assert spec["paths"][path][method]["security"] == [{"APIKeyHeader": []}], path
    assert "security" not in spec["paths"]["/healthz"]["get"]
    assert spec["info"]["title"] == "agent-api"
