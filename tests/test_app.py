import logging

import httpx
import pytest

from conftest import HEADERS, KEY, chat_body, make_settings
from agent_api.app import create_app


@pytest.mark.parametrize("path", ["/healthz", "/health"])
async def test_health_is_public(client, path):
    r = await client.get(path)
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_health_alias_is_public_in_openapi(client):
    spec = (await client.get("/openapi.json")).json()
    assert "security" not in spec["paths"]["/health"]["get"]


async def test_preflight_allowed_origin(client):
    r = await client.options(
        "/chat",
        headers={
            "Origin": "http://localhost:4200",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-api-key",
        },
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "http://localhost:4200"
    assert "x-api-key" in r.headers["access-control-allow-headers"].lower()
    assert "access-control-allow-credentials" not in r.headers


async def test_preflight_other_origin(client):
    r = await client.options(
        "/chat",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert r.headers.get("access-control-allow-origin") != "https://evil.example"


async def test_access_log_has_no_question_or_key(client, caplog):
    caplog.set_level(logging.DEBUG)
    question = "a very private question 12345"
    r = await client.post("/chat", json=chat_body(question=question), headers=HEADERS)
    assert r.status_code == 200
    access = [rec.getMessage() for rec in caplog.records if rec.name == "agent_api.access"]
    assert any(m.startswith("POST /chat 200") for m in access)
    full_log = caplog.text
    assert question not in full_log
    assert KEY not in full_log


async def test_lifespan_runs_startup_checks():
    app = create_app(make_settings())
    async with app.router.lifespan_context(app):
        pass


async def test_validation_errors_are_400(client):
    r = await client.post("/chat", json={"protocolVersion": 1}, headers=HEADERS)
    assert r.status_code == 400
    assert isinstance(r.json()["detail"], list)
