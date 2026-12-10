"""Profile URL ingestion: a private-address guard, a bounded fetcher, text extraction and a store."""

import asyncio
import ipaddress
import re
import socket
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

MAX_REDIRECTS = 3
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024
STORE_CAPACITY = 500
ALLOWED_CONTENT_TYPES = ("text/html", "text/plain")
USER_AGENT = "agent-api/0.1 (+profile reader)"

Resolver = Callable[[str, int], Awaitable[list[str]]]


class FetchError(Exception):
    """A fetch refused or failed. The message is ours, safe to store and return."""


@dataclass
class FetchedPage:
    url: str
    content_type: str
    body: str


@dataclass
class Source:
    source_id: str
    url: str
    status: Literal["ingesting", "ready", "failed"]
    error: str | None = None
    title: str | None = None
    text: str = ""

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or self.url


# ---- private-address guard ------------------------------------------------------------------


async def system_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


async def check_url(url: str, resolver: Resolver) -> None:
    """Raises `FetchError` unless the URL is http(s) and every address of its host is public."""
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise FetchError("only http and https URLs can be fetched")
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    try:
        addresses = await resolver(parts.hostname, port)
    except OSError as exc:
        raise FetchError(f"could not resolve {parts.hostname}") from exc
    if not addresses:
        raise FetchError(f"could not resolve {parts.hostname}")
    for address in addresses:
        if not is_public_address(address):
            raise FetchError(f"{parts.hostname} resolves to a non-public address")


# ---- fetcher --------------------------------------------------------------------------------


async def fetch_page(
    url: str,
    *,
    timeout: float,
    resolver: Resolver = system_resolver,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchedPage:
    """Fetches an HTML or text page, re-checking the address of every redirect hop."""
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        transport=transport,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9"},
    ) as client:
        async with asyncio.timeout(timeout):
            current = url
            for _hop in range(MAX_REDIRECTS + 1):
                await check_url(current, resolver)
                async with client.stream("GET", current) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError(f"HTTP {response.status_code} without a Location")
                        current = urljoin(current, location)
                        continue
                    if not response.is_success:
                        raise FetchError(f"HTTP {response.status_code}")
                    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if content_type not in ALLOWED_CONTENT_TYPES:
                        raise FetchError(f"unsupported content type {content_type or 'unknown'}")
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk[: MAX_DOWNLOAD_BYTES - len(data)])
                        if len(data) >= MAX_DOWNLOAD_BYTES:
                            break
                    encoding = response.charset_encoding or "utf-8"
                    body = bytes(data).decode(encoding, errors="replace")
                    return FetchedPage(url=current, content_type=content_type, body=body)
            raise FetchError(f"more than {MAX_REDIRECTS} redirects")


# ---- extraction -----------------------------------------------------------------------------

_WS = re.compile(r"\s+")


def _collapse(text: str) -> str:
    return _WS.sub(" ", text).strip()


def extract(page: FetchedPage, max_chars: int) -> tuple[str | None, str]:
    """Returns the page title and its readable text, truncated to `max_chars`."""
    if page.content_type == "text/plain":
        return None, _collapse(page.body)[:max_chars]

    soup = BeautifulSoup(page.body, "html.parser")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    title = _collapse(soup.title.get_text(" ")) if soup.title else None
    meta = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    description = _collapse(str(meta.get("content", ""))) if meta else ""
    body = _collapse((soup.body or soup).get_text(" "))

    parts = [p for p in (title, description, body) if p]
    return title or None, "\n\n".join(parts)[:max_chars]


# ---- store ----------------------------------------------------------------------------------


class SourceStore:
    """An in-memory LRU of sources. One event loop serves every request, so no lock is needed."""

    def __init__(self, capacity: int = STORE_CAPACITY) -> None:
        self.capacity = capacity
        self._items: OrderedDict[str, Source] = OrderedDict()

    def put(self, source: Source) -> None:
        self._items[source.source_id] = source
        self._items.move_to_end(source.source_id)
        while len(self._items) > self.capacity:
            self._items.popitem(last=False)

    def get(self, source_id: str) -> Source | None:
        source = self._items.get(source_id)
        if source is not None:
            self._items.move_to_end(source_id)
        return source

    def __len__(self) -> int:
        return len(self._items)
