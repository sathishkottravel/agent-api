import pytest

from conftest import HEADERS, chat_body


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/chat", chat_body(protocolVersion=2)),
        ("/sources", {"protocolVersion": 2, "kind": "url", "url": "https://example.com"}),
        ("/chat", {k: v for k, v in chat_body().items() if k != "question"}),
        ("/sources", {"protocolVersion": 1, "kind": "document", "url": "https://example.com"}),
        ("/chat", chat_body(question="x" * 4001)),
        ("/chat", chat_body(sourceIds=[f"src_{i}" for i in range(6)])),
        ("/chat", chat_body(history=[{"role": "system", "content": "hi"}])),
        ("/chat", chat_body(sourceIds="src_1")),
    ],
)
async def test_invalid_requests_are_400(client, path, body):
    r = await client.post(path, json=body, headers=HEADERS)
    assert r.status_code == 400, r.text
    assert "detail" in r.json()
    assert not r.headers["content-type"].startswith("text/event-stream")


async def test_unsupported_version_creates_no_source(app, client):
    r = await client.post(
        "/sources", json={"protocolVersion": 2, "kind": "url", "url": "https://example.com"}, headers=HEADERS
    )
    assert r.status_code == 400
    assert len(app.state.store) == 0


async def test_unknown_fields_are_ignored(client):
    r = await client.post("/chat", json=chat_body(futureField={"x": 1}), headers=HEADERS)
    assert r.status_code == 200


async def test_chat_documented_as_event_stream(client):
    spec = (await client.get("/openapi.json")).json()
    ok = spec["paths"]["/chat"]["post"]["responses"]["200"]
    assert "text/event-stream" in ok["content"]
    for event_type in ("text-delta", "citation", "tool-start", "tool-end", "done", "error"):
        assert event_type in ok["description"]
    assert '"type":"done"' in ok["content"]["text/event-stream"]["example"]
    assert "ChatRequest" in str(spec["paths"]["/chat"]["post"]["requestBody"])
