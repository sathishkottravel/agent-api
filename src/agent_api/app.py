"""The application factory: middleware, routers, error handling and startup checks."""

import functools
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .auth import check_auth_config
from .models import ModelRegistry
from .ratelimit import rate_limit_handler
from .routes import protected, public
from .settings import Settings
from .sources import SourceStore, fetch_page

access_log = logging.getLogger("agent_api.access")

try:
    __version__ = version("agent-api")
except PackageNotFoundError:  # pragma: no cover - running from a source tree
    __version__ = "0.0.0"

DESCRIPTION = """\
Backend for the ProfileLens app (protocol v1): read a profile URL, then stream answers about it
from Gemini, OpenAI or Claude.

Protected endpoints need an `X-API-Key` header: click **Authorize** and enter a key.
"""


class AccessLogMiddleware:
    """Logs method, path, status and duration once per request. Never headers, query or body."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            ms = (time.perf_counter() - start) * 1000
            access_log.info("%s %s %s %.0fms", scope["method"], scope["path"], status, ms)


async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """400, not FastAPI's default 422: the frontend treats only 400 as a non-retryable request."""
    errors = [{k: v for k, v in e.items() if k not in ("input", "url", "ctx")} for e in exc.errors()]
    return JSONResponse(status_code=400, content={"detail": jsonable_encoder(errors)})


def validate_startup(settings: Settings, registry: ModelRegistry) -> None:
    check_auth_config(settings)
    registry.validate_startup()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    registry = ModelRegistry(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        validate_startup(settings, registry)
        yield

    app = FastAPI(title="agent-api", version=__version__, description=DESCRIPTION, lifespan=lifespan)
    app.state.settings = settings
    app.state.registry = registry
    app.state.store = SourceStore()
    app.state.fetch_page = functools.partial(fetch_page, timeout=settings.fetch_timeout_seconds)

    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(RateLimitExceeded, rate_limit_handler)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Accept", "X-API-Key"],
        allow_credentials=False,
    )
    app.add_middleware(AccessLogMiddleware)

    app.include_router(public)
    app.include_router(protected)
    return app
