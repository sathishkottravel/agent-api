# Spec Delta

## Purpose

Defines how the service is configured, packaged and run, so the same container image runs locally, in Docker and on Google Cloud Run, configured only through its environment.

## ADDED Requirements

### Requirement: Configuration from the environment
All settings SHALL come from environment variables, optionally loaded from a local `.env` file. This covers API keys, provider credentials, models, CORS origins and limits. Environment variables SHALL take precedence over `.env`. Invalid values SHALL fail startup with a message naming the setting.

#### Scenario: Override by environment
- **WHEN** `.env` sets the default model to an OpenAI model and the environment sets it to a Gemini model
- **THEN** the service uses the Gemini model

#### Scenario: Invalid number
- **WHEN** the maximum question length is set to `abc`
- **THEN** startup fails with a message naming that setting

### Requirement: Health check
`GET /healthz` SHALL respond `200` with `{ "status": "ok" }` without calling any model provider or external service.

#### Scenario: Liveness probe
- **WHEN** Cloud Run probes `GET /healthz`
- **THEN** the API responds `200` within a few milliseconds, even when no provider is reachable

### Requirement: Container listens on the platform port
The container SHALL listen on `0.0.0.0` at the port given by the `PORT` environment variable, defaulting to `8080`. It SHALL run as a non-root user.

#### Scenario: Cloud Run port
- **WHEN** the container starts with `PORT=9000`
- **THEN** the API is reachable on port 9000

### Requirement: No secrets in the image
The container image SHALL NOT contain `.env` files, provider keys or API keys. Secrets SHALL be supplied at runtime through environment variables or Secret Manager references.

#### Scenario: Inspect image
- **WHEN** the built image's filesystem is searched for `.env`
- **THEN** no such file exists

### Requirement: Request size limits
The API SHALL reject a chat request with HTTP 400 when its `question` exceeds the configured maximum length or it lists more `sourceIds` than the configured maximum. It SHALL do so before any ingestion or model work.

#### Scenario: Oversized question
- **WHEN** a client sends a question longer than the configured maximum
- **THEN** the API responds `400` and no model is called

### Requirement: Logs without sensitive content
The service SHALL log one line per request with method, path, status and duration. It SHALL NOT log API keys, provider keys, `Authorization` or `X-API-Key` headers, or question text.

#### Scenario: Chat request logged
- **WHEN** a chat request completes
- **THEN** the log contains its method, path, status and duration, and does not contain the question text or the API key
