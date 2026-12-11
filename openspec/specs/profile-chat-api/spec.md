# profile-chat-api Specification

## Purpose

Serves the ProfileLens backend protocol v1, so the ProfileLens app can ingest a profile URL and stream answers to questions about it from a real language model without any frontend changes.

## Requirements

### Requirement: Protocol v1 compatibility
The API SHALL implement the endpoints, payloads and stream events of ProfileLens backend protocol v1 (`profile-lens/docs/backend-protocol.md`). Request bodies SHALL carry `protocolVersion: 1`. Any other version SHALL be rejected with HTTP 400.

#### Scenario: Supported version
- **WHEN** a client sends `POST /chat` with `protocolVersion: 1` and a valid body
- **THEN** the API responds `200` with `Content-Type: text/event-stream`

#### Scenario: Unsupported version
- **WHEN** a client sends `POST /sources` with `protocolVersion: 2`
- **THEN** the API responds `400` and does not create a source

### Requirement: Invalid requests are rejected
Requests with a missing field, a field of the wrong type, or an unknown `kind` SHALL be rejected with HTTP 400 and a JSON error body. They SHALL NOT be rejected with HTTP 422 or with a stream.

#### Scenario: Missing question
- **WHEN** a client sends `POST /chat` without a `question`
- **THEN** the API responds `400` with a JSON body describing the problem

#### Scenario: Document ingestion not supported
- **WHEN** a client sends `POST /sources` with `kind: "document"`
- **THEN** the API responds `400`

### Requirement: Profile URL ingestion
`POST /sources` with `kind: "url"` and an absolute `http` or `https` URL SHALL fetch the page within the request, extract its readable text, and return `202` with a new `sourceId` and a final status. The status SHALL be `ready` when text was extracted, and `failed` with an `error` explanation otherwise.

#### Scenario: Readable page
- **WHEN** a client ingests a URL whose page returns HTML containing text
- **THEN** the response is `202` with status `ready`, and `GET /sources/{sourceId}` reports `ready`

#### Scenario: Unreachable or blocked page
- **WHEN** a client ingests a URL whose fetch fails, times out, or returns a non-2xx status
- **THEN** the response is `202` with status `failed` and an `error` string, and `GET /sources/{sourceId}` reports the same

#### Scenario: Non-http URL
- **WHEN** a client ingests `file:///etc/passwd` or `ftp://example.com`
- **THEN** the API responds `400` and fetches nothing

### Requirement: Ingestion does not reach private networks
The API SHALL NOT fetch URLs whose host resolves to a loopback, private, link-local or cloud metadata address. Such sources SHALL end as `failed`.

#### Scenario: Metadata server
- **WHEN** a client ingests `http://169.254.169.254/computeMetadata/v1/`
- **THEN** no request is made to that address and the source status is `failed`

### Requirement: Ingested content is bounded
The API SHALL bound each fetch by a timeout, a maximum download size and a maximum stored text length. Text beyond the limit SHALL be truncated, not rejected.

#### Scenario: Very large page
- **WHEN** a client ingests a page whose extracted text exceeds the maximum stored length
- **THEN** the source becomes `ready` with its text truncated to the limit

### Requirement: Ingestion status lookup
`GET /sources/{sourceId}` SHALL return the source's current status. For an id the server does not know, for example after a restart, it SHALL return status `failed` with an `error`. It SHALL NOT return HTTP 404 in that case.

#### Scenario: Unknown source
- **WHEN** a client requests the status of `src_doesnotexist`
- **THEN** the API responds `200` with `{ "sourceId": "src_doesnotexist", "status": "failed", "error": ... }`

### Requirement: Streamed chat replies
`POST /chat` SHALL stream the model's answer as `text-delta` events in order. The answer SHALL be grounded in the text of the requested sources and in the conversation `history`. The stream SHALL end with exactly one `done` or `error` event.

#### Scenario: Normal reply
- **WHEN** a client asks a question about a `ready` source
- **THEN** the stream contains one or more `text-delta` events followed by exactly one `done` event, and nothing after it

#### Scenario: No sources
- **WHEN** a client sends a chat request with an empty `sourceIds` list
- **THEN** the API still streams a reply from the model and ends with `done`

#### Scenario: Truncated by length
- **WHEN** the model stops because it reached its output token limit
- **THEN** the stream ends with `done` and `finishReason: "length"`

### Requirement: Source reading is reported as tool activity
When a chat request has sources, the stream SHALL emit a `tool-start` event with a human-readable `label` before the answer text, and a matching `tool-end` event with the same `toolCallId`.

#### Scenario: Reading a profile
- **WHEN** a client asks a question with one `ready` source from `linkedin.com`
- **THEN** a `tool-start` event with a label naming the source host and a matching `tool-end` with status `ok` precede the first `text-delta`

### Requirement: Citations for used sources
After the answer text and before `done`, the stream SHALL emit one `citation` event for each requested source. Each citation SHALL carry the source's `sourceId`, a `title`, and the source `url`. The `sourceId` SHALL be one of the request's `sourceIds`.

#### Scenario: One source cited
- **WHEN** a reply drew on source `src_7f3a`
- **THEN** the stream contains a `citation` event with `sourceId: "src_7f3a"` before `done`

### Requirement: Unknown sources fail the reply
When any requested `sourceId` is unknown or not `ready`, the stream SHALL send a single retryable `error` event with code `source_unavailable` and SHALL NOT call a model.

#### Scenario: Source lost after restart
- **WHEN** a client sends a chat request with a `sourceId` the server does not know
- **THEN** the stream contains only `{ "type": "error", "code": "source_unavailable", "retryable": true }`

### Requirement: Model failures are classified
Model failures SHALL end the stream with an `error` event, using a protocol code: `rate_limited` (retryable) for provider rate limits, `unavailable` (retryable) for connection or 5xx failures, `timeout` (retryable) for timeouts, and `internal` (retryable) otherwise. The `message` SHALL NOT include stack traces or secrets.

#### Scenario: Provider rate limit
- **WHEN** the model provider rejects the call with a rate-limit error mid-request
- **THEN** the stream ends with `error`, `code: "rate_limited"`, `retryable: true`

#### Scenario: Unexpected exception
- **WHEN** an unexpected exception occurs while streaming
- **THEN** the stream ends with `error`, `code: "internal"`, and the message contains no traceback

### Requirement: Keep-alive during silence
While a reply is open and no event has been sent for 15 seconds, the API SHALL send an SSE comment line (`: ping`).

#### Scenario: Slow first token
- **WHEN** the model takes 20 seconds to produce its first token
- **THEN** at least one `: ping` comment is sent before the first `text-delta`

### Requirement: Streams are not buffered
Chat responses SHALL carry `Cache-Control: no-cache` and `X-Accel-Buffering: no`, so proxies forward events as they are produced.

#### Scenario: Streaming headers
- **WHEN** a client opens a chat stream
- **THEN** the response includes `Cache-Control: no-cache` and `X-Accel-Buffering: no`

### Requirement: Cancellation on disconnect
When the client disconnects during a reply, the API SHALL stop generating and cancel the in-flight model call. No further events SHALL be written.

#### Scenario: User presses stop
- **WHEN** the client aborts the request after the first `text-delta`
- **THEN** the model call is cancelled and the server does not keep streaming tokens
