"""Per-caller rate limiting of `POST /chat`, counted in memory (the service runs one instance)."""

import hashlib

from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded

from .settings import Settings


def caller_key(request: Request) -> str:
    """`<limit>:<caller>`. slowapi gives `chat_limit` only this key, so it carries the app's limit."""
    settings: Settings = request.app.state.settings
    if settings.auth_disabled:
        caller = request.client.host if request.client else "unknown"
    else:
        # Hashed, because slowapi logs the key when a limit is hit.
        caller = hashlib.sha256(request.headers.get("X-API-Key", "").encode()).hexdigest()[:16]
    return f"{settings.chat_rate_limit_per_minute}:{caller}"


def chat_limit(key: str) -> str:
    return f"{key.split(':', 1)[0]}/minute"


def chat_limit_disabled(request: Request) -> bool:
    return request.app.state.settings.chat_rate_limit_per_minute == 0


limiter = Limiter(key_func=caller_key)


async def rate_limit_handler(_: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={"detail": "rate limit exceeded, try again in a minute"},
        headers={"Retry-After": "60"},
    )
