"""ProfileLens backend protocol v1, mirroring `profile-lens/.../chat-api/protocol.ts`."""

import json
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, field_validator

from .settings import Settings

ErrorCode = Literal[
    "invalid_request",
    "source_unavailable",
    "rate_limited",
    "unavailable",
    "timeout",
    "internal",
    "protocol",
]


class _Wire(BaseModel):
    # Unknown fields from newer clients are ignored, never rejected.
    model_config = ConfigDict(extra="ignore")


class IngestRequest(_Wire):
    """Body of `POST /sources`. Only `kind: "url"` exists in v1."""

    protocolVersion: Literal[1]
    kind: Literal["url"]
    url: str

    @field_validator("url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        parts = urlsplit(value.strip())
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            raise ValueError("url must be an absolute http or https URL")
        return value.strip()


class IngestionStatus(_Wire):
    """Response of `POST /sources` and `GET /sources/{sourceId}`."""

    sourceId: str
    status: Literal["ingesting", "ready", "failed"]
    error: str | None = None


class HistoryMessage(_Wire):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(_Wire):
    """Body of `POST /chat`. `model` is an extension: ProfileLens v1 never sends it."""

    protocolVersion: Literal[1]
    conversationId: str
    question: str
    sourceIds: list[str] = []
    history: list[HistoryMessage] = []
    attempt: int = 1
    model: str | None = None


def validation_error(field: str, message: str) -> RequestValidationError:
    """A request error with the same shape as Pydantic's, answered with 400 by the app."""
    return RequestValidationError([{"loc": ("body", field), "msg": message, "type": "value_error"}])


def enforce_limits(body: ChatRequest, settings: Settings) -> None:
    """Applies the configured size limits before any ingestion or model work."""
    if len(body.question) > settings.max_question_chars:
        raise validation_error("question", f"question exceeds {settings.max_question_chars} characters")
    if len(body.sourceIds) > settings.max_sources_per_chat:
        raise validation_error("sourceIds", f"at most {settings.max_sources_per_chat} sourceIds are allowed")


# Stream events. Builders return plain dicts, so optional fields are omitted rather than null.

def text_delta(delta: str) -> dict[str, Any]:
    return {"type": "text-delta", "delta": delta}


def citation(source_id: str, title: str | None, url: str | None) -> dict[str, Any]:
    c: dict[str, Any] = {"sourceId": source_id}
    if title:
        c["title"] = title
    if url:
        c["url"] = url
    return {"type": "citation", "citation": c}


def tool_start(tool_call_id: str, name: str, label: str) -> dict[str, Any]:
    return {"type": "tool-start", "toolCallId": tool_call_id, "name": name, "label": label}


def tool_end(tool_call_id: str, status: Literal["ok", "error"]) -> dict[str, Any]:
    return {"type": "tool-end", "toolCallId": tool_call_id, "status": status}


def done(finish_reason: Literal["stop", "length"]) -> dict[str, Any]:
    return {"type": "done", "finishReason": finish_reason}


def error(code: ErrorCode, message: str | None = None, retryable: bool = True) -> dict[str, Any]:
    e: dict[str, Any] = {"type": "error", "code": code, "retryable": retryable}
    if message:
        e["message"] = message
    return e


def sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"


PING = ": ping\n\n"

CHAT_STREAM_DESCRIPTION = """\
A Server-Sent Events stream. Each event is one `data:` line holding a JSON object, then a blank line.
`: ping` comment lines are sent after 15 s of silence.

| `type` | Fields | Meaning |
|---|---|---|
| `tool-start` | `toolCallId, name, label` | Reading a source, e.g. "Reading example.com" |
| `tool-end` | `toolCallId, status` | That read finished (`ok` or `error`) |
| `text-delta` | `delta` | The next piece of Markdown, appended in order |
| `citation` | `citation: { sourceId, title?, url? }` | One per requested source, after the text |
| `done` | `finishReason: stop \\| length` | The reply is complete |
| `error` | `code, retryable, message?` | The reply failed; ends the stream |

Exactly one `done` or `error` event ends every stream. Error codes: `source_unavailable`,
`rate_limited`, `unavailable`, `timeout`, `internal`.
"""

CHAT_STREAM_EXAMPLE = (
    sse(tool_start("t1", "read_source", "Reading example.com"))
    + sse(tool_end("t1", "ok"))
    + sse(text_delta("Jane's strongest skills are "))
    + sse(text_delta("**Angular** and **TypeScript**."))
    + sse(citation("src_7f3a", "Jane Doe", "https://example.com/jane"))
    + sse(done("stop"))
)
