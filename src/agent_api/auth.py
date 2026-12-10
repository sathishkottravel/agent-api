"""Static API-key access control through the `X-API-Key` header."""

import hmac
import logging

from fastapi import HTTPException, Request, Security, status
from fastapi.security import APIKeyHeader

from .settings import Settings

log = logging.getLogger(__name__)

api_key_header = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,
    description="One of the keys configured in `API_KEYS`.",
)


def check_auth_config(settings: Settings) -> None:
    """Fails startup when no key is configured, unless auth is explicitly disabled."""
    if settings.auth_disabled:
        log.warning("AUTH_DISABLED=true: protected endpoints accept requests without X-API-Key")
        return
    if not settings.api_keys:
        raise RuntimeError("API_KEYS is not set: configure at least one key, or set AUTH_DISABLED=true")


def key_matches(candidate: str | None, settings: Settings) -> bool:
    """Compares the candidate against every configured key in constant time."""
    if not candidate:
        return False
    given = candidate.encode()
    matched = False
    for key in settings.api_keys:
        # Check every key, so timing does not reveal which one matched.
        matched |= hmac.compare_digest(given, key.get_secret_value().encode())
    return matched


async def require_api_key(request: Request, api_key: str | None = Security(api_key_header)) -> None:
    settings: Settings = request.app.state.settings
    if settings.auth_disabled:
        return
    if not key_matches(api_key, settings):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="invalid or missing API key")
