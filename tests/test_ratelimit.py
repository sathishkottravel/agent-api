import logging

import httpx
import pytest

from conftest import HEADERS, KEY, chat_body


def connect(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def chat(client, headers=HEADERS, **overrides):
    return await client.post("/chat", json=chat_body(**overrides), headers=headers)


@pytest.fixture
def limited_app(app_factory):
    return app_factory(api_keys=[KEY, "other-key"], chat_rate_limit_per_minute=2)


async def test_over_the_limit_is_429_and_no_model_called(limited_app, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    calls = 0

    async def spy(*args, **kwargs):
        nonlocal calls
        calls += 1
        yield "x"

    monkeypatch.setattr(limited_app.state.registry, "stream_reply", spy)
    async with connect(limited_app) as c:
        assert [(await chat(c)).status_code for _ in range(2)] == [200, 200]
        r = await chat(c, headers={**HEADERS, "Origin": "http://localhost:4200"})
    assert r.status_code == 429
    assert r.json() == {"detail": "rate limit exceeded, try again in a minute"}
    assert r.headers["retry-after"] == "60"
    assert r.headers["access-control-allow-origin"] == "http://localhost:4200"
    assert calls == 2
    assert "ratelimit" in caplog.text  # slowapi logs the caller
    assert KEY not in caplog.text


async def test_other_keys_and_endpoints_are_unaffected(limited_app):
    async with connect(limited_app) as c:
        assert [(await chat(c)).status_code for _ in range(3)] == [200, 200, 429]
        assert (await chat(c, headers={"X-API-Key": "other-key"})).status_code == 200
        assert (await c.get("/models", headers=HEADERS)).status_code == 200


async def test_rejected_requests_do_not_count(limited_app):
    async with connect(limited_app) as c:
        for _ in range(3):
            assert (await chat(c, headers={"X-API-Key": "nope"})).status_code == 401
            assert (await chat(c, protocolVersion=2)).status_code == 400
        assert [(await chat(c)).status_code for _ in range(3)] == [200, 200, 429]


async def test_zero_disables_the_limit(app_factory):
    async with connect(app_factory(chat_rate_limit_per_minute=0)) as c:
        assert {(await chat(c)).status_code for _ in range(30)} == {200}


async def test_auth_disabled_limits_by_address(app_factory):
    app = app_factory(api_keys=[], auth_disabled=True, chat_rate_limit_per_minute=2)
    async with connect(app) as c:
        # A changing key header must not buy a new allowance.
        statuses = [(await chat(c, headers={"X-API-Key": str(i)})).status_code for i in range(3)]
    assert statuses == [200, 200, 429]
