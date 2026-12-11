"""Provider-agnostic model layer: registry, streaming, the keyless echo model and error mapping."""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from .protocol import ErrorCode
from .settings import Settings

ECHO_MODEL = "echo:default"

# provider -> (Settings field, environment variable)
PROVIDER_KEYS: dict[str, tuple[str, str]] = {
    "google_genai": ("google_api_key", "GOOGLE_API_KEY"),
    "openai": ("openai_api_key", "OPENAI_API_KEY"),
    "anthropic": ("anthropic_api_key", "ANTHROPIC_API_KEY"),
}
PROVIDERS = (*PROVIDER_KEYS, "echo")

Role = Literal["system", "user", "assistant"]
Message = tuple[Role, str]


class ModelError(ValueError):
    """A model id that cannot be used. The message is safe to return to clients."""


@dataclass(frozen=True)
class Finish:
    reason: Literal["stop", "length"]


def parse_model_id(model_id: str) -> tuple[str, str]:
    provider, sep, name = model_id.partition(":")
    if not sep or not name or provider not in PROVIDERS:
        raise ModelError(f"invalid model id {model_id!r}: expected <provider>:<name> with provider in {PROVIDERS}")
    return provider, name


# ---- chunk helpers --------------------------------------------------------------------------


def text_of(content: Any) -> str:
    """Text of a chunk's `content`: a string, or a list of blocks of which only text is kept."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return ""


def raw_finish_reason(metadata: dict[str, Any] | None) -> Any:
    if not metadata:
        return None
    return metadata.get("finish_reason") or metadata.get("stop_reason")


def normalize_finish_reason(reason: Any) -> Literal["stop", "length"]:
    """OpenAI `length`, Anthropic `max_tokens` and Gemini `MAX_TOKENS` mean `length`."""
    name = str(getattr(reason, "name", reason) or "").lower()
    return "length" if name in ("length", "max_tokens") or name.endswith(".max_tokens") else "stop"


# ---- error mapping --------------------------------------------------------------------------


def _class_names(exc: BaseException) -> list[str]:
    return [cls.__name__ for cls in type(exc).__mro__]


def _status_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def classify(exc: BaseException) -> tuple[ErrorCode, str]:
    """Maps any provider exception to a protocol error code, by duck typing.

    The message is the exception's class name only: `str(exc)` could echo prompts or keys.
    """
    names = _class_names(exc)
    status = _status_of(exc)
    message = type(exc).__name__
    if isinstance(exc, (asyncio.TimeoutError, httpx.TimeoutException)) or any("Timeout" in n for n in names):
        return "timeout", message
    if status == 429 or any("RateLimit" in n or "ResourceExhausted" in n for n in names):
        return "rate_limited", message
    if (status is not None and status >= 500) or any("Connection" in n or "Unavailable" in n for n in names):
        return "unavailable", message
    return "internal", message


# ---- registry -------------------------------------------------------------------------------


def _default_factory(name: str, **kwargs: Any) -> Any:
    from langchain.chat_models import init_chat_model

    return init_chat_model(name, **kwargs)


class ModelRegistry:
    def __init__(self, settings: Settings, factory: Callable[..., Any] = _default_factory) -> None:
        self.settings = settings
        self.factory = factory
        allowed = [m for m in settings.allowed_models if not m.startswith("echo:")]
        if settings.enable_echo_model:
            allowed.append(ECHO_MODEL)
        self.allowed: list[str] = list(dict.fromkeys(allowed))
        self._cache: dict[str, Any] = {}

    def _key(self, provider: str) -> str | None:
        if provider not in PROVIDER_KEYS:
            return None
        secret = getattr(self.settings, PROVIDER_KEYS[provider][0])
        return secret.get_secret_value() if secret else None

    def has_credentials(self, model_id: str) -> bool:
        provider, _ = parse_model_id(model_id)
        return provider == "echo" or self._key(provider) is not None

    def available(self) -> list[str]:
        """Allowed models whose provider has credentials."""
        return [m for m in self.allowed if self.has_credentials(m)]

    def validate_startup(self) -> None:
        for model_id in self.allowed:
            parse_model_id(model_id)
        default = self.settings.default_model
        if default not in self.allowed:
            hint = " (set ENABLE_ECHO_MODEL=true)" if default == ECHO_MODEL else ""
            raise RuntimeError(f"DEFAULT_MODEL {default!r} is not in ALLOWED_MODELS{hint}")
        provider, _ = parse_model_id(default)
        if not self.has_credentials(default):
            env = PROVIDER_KEYS[provider][1]
            raise RuntimeError(f"DEFAULT_MODEL {default!r} needs {env}, which is not set")

    def resolve(self, requested: str | None) -> str:
        """The model for a request: the requested one if allowed and configured, else the default."""
        if requested is None:
            return self.settings.default_model
        if requested not in self.allowed:
            raise ModelError(f"model {requested!r} is not allowed")
        if not self.has_credentials(requested):
            raise ModelError(f"model {requested!r} is not configured on this server")
        return requested

    def chat_model(self, model_id: str) -> Any:
        if model_id not in self._cache:
            provider, name = parse_model_id(model_id)
            self._cache[model_id] = self.factory(
                name,
                model_provider=provider,
                api_key=self._key(provider),
                max_tokens=self.settings.max_output_tokens,
                timeout=self.settings.model_timeout_seconds,
                max_retries=1,
            )
        return self._cache[model_id]

    async def stream_reply(self, model_id: str, messages: list[Message]) -> AsyncIterator[str | Finish]:
        """Yields text pieces, then exactly one `Finish`."""
        provider, _ = parse_model_id(model_id)
        if provider == "echo":
            async for item in self._echo(messages):
                yield item
            return

        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

        kinds = {"system": SystemMessage, "user": HumanMessage, "assistant": AIMessage}
        lc_messages = [kinds[role](content=content) for role, content in messages]
        reason: Any = None
        async for chunk in self.chat_model(model_id).astream(lc_messages):
            text = text_of(chunk.content)
            if text:
                yield text
            reason = raw_finish_reason(getattr(chunk, "response_metadata", None)) or reason
        yield Finish(normalize_finish_reason(reason))

    async def _echo(self, messages: list[Message]) -> AsyncIterator[str | Finish]:
        question = next((c for role, c in reversed(messages) if role == "user"), "")
        words = f"You asked: {question}".split(" ")
        delay = self.settings.echo_delay_ms / 1000
        for i, word in enumerate(words):
            if delay:
                await asyncio.sleep(delay)
            yield word if i == len(words) - 1 else word + " "
        yield Finish("stop")
