import httpx
import pytest

from conftest import HEADERS
from agent_api.sources import (
    FetchError,
    FetchedPage,
    Source,
    SourceStore,
    extract,
    fetch_page,
)


def resolver_for(table: dict[str, str]):
    async def resolve(host: str, port: int) -> list[str]:
        return [table[host]]

    return resolve


class Recorder:
    """An httpx transport that records requests and answers from a routing table."""

    def __init__(self, routes: dict[str, httpx.Response]) -> None:
        self.routes = routes
        self.requests: list[str] = []

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            return self.routes[str(request.url)]

        return httpx.MockTransport(handler)


# ---- private-address guard ------------------------------------------------------------------


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.1", "::1", "::ffff:127.0.0.1"])
async def test_private_addresses_refused_without_request(address):
    rec = Recorder({})
    with pytest.raises(FetchError, match="non-public"):
        await fetch_page(
            "http://target.example/", timeout=5, resolver=resolver_for({"target.example": address}), transport=rec.transport()
        )
    assert rec.requests == []


async def test_redirect_to_private_host_refused():
    rec = Recorder({"http://public.example/": httpx.Response(302, headers={"Location": "http://internal.example/x"})})
    resolver = resolver_for({"public.example": "93.184.216.34", "internal.example": "10.1.2.3"})
    with pytest.raises(FetchError, match="non-public"):
        await fetch_page("http://public.example/", timeout=5, resolver=resolver, transport=rec.transport())
    assert rec.requests == ["http://public.example/"]


async def test_too_many_redirects():
    routes = {f"http://a.example/{i}": httpx.Response(301, headers={"Location": f"/{i + 1}"}) for i in range(5)}
    rec = Recorder(routes)
    with pytest.raises(FetchError, match="redirects"):
        await fetch_page("http://a.example/0", timeout=5, resolver=resolver_for({"a.example": "93.184.216.34"}), transport=rec.transport())
    assert len(rec.requests) == 4


async def test_non_http_scheme_refused():
    with pytest.raises(FetchError):
        await fetch_page("ftp://example.com/", timeout=5, resolver=resolver_for({}))


async def test_follows_public_redirect_and_reads_html():
    rec = Recorder(
        {
            "http://a.example/": httpx.Response(302, headers={"Location": "https://a.example/home"}),
            "https://a.example/home": httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"}, text="<p>hi</p>"),
        }
    )
    page = await fetch_page("http://a.example/", timeout=5, resolver=resolver_for({"a.example": "93.184.216.34"}), transport=rec.transport())
    assert page.url == "https://a.example/home"
    assert page.body == "<p>hi</p>"


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(403, text="no"), "HTTP 403"),
        (httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=b"%PDF"), "content type"),
    ],
)
async def test_fetch_failures(response, message):
    rec = Recorder({"http://a.example/": response})
    with pytest.raises(FetchError, match=message):
        await fetch_page("http://a.example/", timeout=5, resolver=resolver_for({"a.example": "93.184.216.34"}), transport=rec.transport())


async def test_download_capped():
    big = "a" * (3 * 1024 * 1024)
    rec = Recorder({"http://a.example/": httpx.Response(200, headers={"Content-Type": "text/plain"}, text=big)})
    page = await fetch_page("http://a.example/", timeout=5, resolver=resolver_for({"a.example": "93.184.216.34"}), transport=rec.transport())
    assert len(page.body) == 2 * 1024 * 1024


# ---- extraction -----------------------------------------------------------------------------


def test_extract_html():
    html = """<html><head><title> Jane  Doe </title><style>p{}</style>
    <meta name="Description" content="Engineer"></head>
    <body><script>alert(1)</script><noscript>enable js</noscript><p>Angular\n\n   and   TS</p></body></html>"""
    title, text = extract(FetchedPage("https://x", "text/html", html), 20000)
    assert title == "Jane Doe"
    assert text == "Jane Doe\n\nEngineer\n\nAngular and TS"
    assert "alert" not in text and "enable js" not in text and "p{}" not in text


def test_extract_truncates():
    html = "<html><body>" + "word " * 10000 + "</body></html>"
    title, text = extract(FetchedPage("https://x", "text/html", html), 100)
    assert title is None
    assert len(text) == 100


def test_extract_plain_text():
    assert extract(FetchedPage("https://x", "text/plain", "a\n\n b"), 100) == (None, "a b")


# ---- store ----------------------------------------------------------------------------------


def test_store_evicts_least_recently_used():
    store = SourceStore(capacity=2)
    for sid in ("a", "b"):
        store.put(Source(sid, "https://x", "ready"))
    store.get("a")
    store.put(Source("c", "https://x", "ready"))
    assert store.get("b") is None
    assert store.get("a") is not None and store.get("c") is not None


# ---- endpoints ------------------------------------------------------------------------------


async def test_ingest_ready(client):
    r = await client.post("/sources", json={"protocolVersion": 1, "kind": "url", "url": "https://example.com/jane"}, headers=HEADERS)
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "ready" and body["sourceId"].startswith("src_")
    assert "error" not in body
    status = await client.get(f"/sources/{body['sourceId']}", headers=HEADERS)
    assert status.json() == {"sourceId": body["sourceId"], "status": "ready"}


async def test_ingest_failed(app, client):
    async def failing(url: str) -> FetchedPage:
        raise FetchError("HTTP 999")

    app.state.fetch_page = failing
    r = await client.post("/sources", json={"protocolVersion": 1, "kind": "url", "url": "https://linkedin.com/in/x"}, headers=HEADERS)
    assert r.status_code == 202
    assert r.json()["status"] == "failed" and r.json()["error"] == "HTTP 999"
    status = (await client.get(f"/sources/{r.json()['sourceId']}", headers=HEADERS)).json()
    assert status["status"] == "failed" and status["error"] == "HTTP 999"


async def test_ingest_timeout_is_failed(app, client):
    async def slow(url: str) -> FetchedPage:
        raise httpx.ReadTimeout("slow")

    app.state.fetch_page = slow
    r = await client.post("/sources", json={"protocolVersion": 1, "kind": "url", "url": "https://slow.example"}, headers=HEADERS)
    assert r.json()["status"] == "failed" and r.json()["error"] == "fetch timed out"


async def test_ingest_metadata_server_is_failed(app, client):
    from functools import partial

    rec = Recorder({})
    app.state.fetch_page = partial(fetch_page, timeout=5, transport=rec.transport())
    r = await client.post(
        "/sources", json={"protocolVersion": 1, "kind": "url", "url": "http://169.254.169.254/computeMetadata/v1/"}, headers=HEADERS
    )
    assert r.status_code == 202
    assert r.json()["status"] == "failed"
    assert rec.requests == []


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com", "example.com"])
async def test_ingest_non_http_is_400(app, client, url):
    called = False

    async def spy(u):
        nonlocal called
        called = True

    app.state.fetch_page = spy
    r = await client.post("/sources", json={"protocolVersion": 1, "kind": "url", "url": url}, headers=HEADERS)
    assert r.status_code == 400
    assert not called


async def test_unknown_source_is_failed_not_404(client):
    r = await client.get("/sources/src_doesnotexist", headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["status"] == "failed" and r.json()["sourceId"] == "src_doesnotexist" and r.json()["error"]
