# api-access Specification

## Purpose

Controls who can call the API and from which browser origins, and documents the API interactively, so a publicly reachable deployment only spends model budget for clients that hold a valid key.

## Requirements

### Requirement: API key protects application endpoints
Requests to `/sources`, `/sources/{sourceId}`, `/chat` and `/models` SHALL carry an `X-API-Key` header matching one of the configured keys. Without a key, or with a wrong key, the API SHALL respond HTTP 401 with a JSON error. It SHALL do no ingestion or model work for such requests.

#### Scenario: Missing key
- **WHEN** a client sends `POST /chat` without an `X-API-Key` header
- **THEN** the API responds `401` and no model is called

#### Scenario: Valid key
- **WHEN** a client sends `POST /chat` with an `X-API-Key` equal to a configured key
- **THEN** the request is processed normally

### Requirement: Several keys for rotation
The server SHALL accept a list of valid API keys, so a new key can be added before the old one is removed. Keys SHALL be compared in constant time, and SHALL never appear in logs or responses.

#### Scenario: Rotating keys
- **WHEN** the configured keys are `old-key` and `new-key`
- **THEN** requests with either key are accepted

### Requirement: Keys are required unless explicitly disabled
The service SHALL refuse to start when no API key is configured. The only exception is when authentication is explicitly disabled by a setting meant for local development. When authentication is disabled, the service SHALL log a warning at startup.

#### Scenario: No keys configured
- **WHEN** the service starts with no API keys and authentication not disabled
- **THEN** startup fails with a message naming the missing setting

#### Scenario: Local development without keys
- **WHEN** authentication is disabled by configuration
- **THEN** protected endpoints accept requests without `X-API-Key`, and a warning is logged at startup

### Requirement: Chat is rate limited per caller
The API SHALL limit `POST /chat` to a configurable number of requests per minute for each API key, 20 by default. When authentication is disabled, it SHALL count per client address instead. Over the limit, it SHALL respond HTTP 429 with a JSON error and a `Retry-After` header, and SHALL call no model. Requests rejected for a missing or wrong key, or a malformed body, SHALL NOT count. A limit of `0` SHALL disable rate limiting.

#### Scenario: Limit exceeded
- **WHEN** a client sends more `POST /chat` requests in a minute than the limit, with the same key
- **THEN** the API responds `429` with `Retry-After` to the excess requests and no model is called for them

#### Scenario: Separate callers
- **WHEN** one API key has used up its limit
- **THEN** requests with another valid key are still accepted

#### Scenario: Limit disabled
- **WHEN** the limit is configured as `0`
- **THEN** no `POST /chat` request is rejected for its rate

### Requirement: Public operational endpoints
The health check, the interactive API docs, and the OpenAPI schema SHALL be reachable without an API key. CORS preflight (`OPTIONS`) requests SHALL be reachable without an API key too.

#### Scenario: Health without key
- **WHEN** a client calls `GET /healthz` or `GET /health` without `X-API-Key`
- **THEN** the API responds `200`

#### Scenario: Preflight without key
- **WHEN** a browser sends an `OPTIONS /chat` preflight from an allowed origin
- **THEN** the API answers the preflight successfully without requiring `X-API-Key`

### Requirement: CORS restricted to configured origins
The API SHALL allow cross-origin requests only from configured origins. It SHALL allow the `GET`, `POST` and `OPTIONS` methods and the `Content-Type`, `Accept` and `X-API-Key` headers. It SHALL NOT allow credentials. The default allowed origin SHALL be `http://localhost:4200`.

#### Scenario: Allowed origin
- **WHEN** a browser at `http://localhost:4200` sends a preflight for `POST /chat` with header `X-API-Key`
- **THEN** the response allows that origin, method and header

#### Scenario: Other origin
- **WHEN** a browser at `https://evil.example` sends a preflight
- **THEN** the response does not include an `Access-Control-Allow-Origin` for that origin

### Requirement: Interactive API documentation
The service SHALL serve Swagger UI at `/docs` and the OpenAPI schema at `/openapi.json`. The schema SHALL describe every endpoint with its request and response schemas, and SHALL declare the `X-API-Key` security scheme on protected endpoints. Swagger UI SHALL let a user enter a key and call protected endpoints.

#### Scenario: Try chat from Swagger
- **WHEN** a user opens `/docs`, clicks Authorize, enters a valid key and executes `POST /sources`
- **THEN** the request succeeds with `202`

#### Scenario: Stream documented
- **WHEN** a user reads the `POST /chat` operation in the OpenAPI schema
- **THEN** it documents a `text/event-stream` response and lists the event types
