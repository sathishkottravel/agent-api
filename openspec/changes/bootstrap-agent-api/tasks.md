# Tasks

## 1. Project scaffolding

- [x] 1.1 Replace `src/profile_api/` with the `src/agent_api/` package skeleton described in design §1 (`__init__.py`, `app.py`, `settings.py`, `auth.py`, `protocol.py`, `sources.py`, `models.py`, `routes.py`). Verify that `pyproject.toml`'s `agent-api = "agent_api:main"` resolves.
- [x] 1.2 Add the dependencies with `uv add`:
  - Runtime: `fastapi`, `uvicorn[standard]`, `pydantic-settings`, `httpx`, `beautifulsoup4`, `langchain`, `langchain-google-genai`, `langchain-openai`, `langchain-anthropic`.
  - Development: `pytest`, `pytest-asyncio`.

  Verify that `uv sync` succeeds and `uv.lock` is updated.
- [x] 1.3 Add a `.gitignore` covering `.env`, `.venv`, `__pycache__` and `.pytest_cache`, and set the pytest config in `pyproject.toml` (`asyncio_mode = "auto"`, `testpaths = ["tests"]`). Verify that `uv run pytest` runs and collects 0 tests without error.

## 2. Settings, app factory and health

- [x] 2.1 Implement `Settings` in `settings.py` with every variable in design §8. Use `SecretStr` for secrets and comma-separated list parsing for `API_KEYS`, `CORS_ORIGINS` and `ALLOWED_MODELS`. Verify with tests for:
  - An env value overriding `.env`.
  - An invalid integer failing with the setting's name.
  - Secrets not appearing in `repr(settings)`.
- [x] 2.2 Implement `create_app(settings)` in `app.py`:
  - CORS: configured origins, the `GET`, `POST` and `OPTIONS` methods, the `Content-Type`, `Accept` and `X-API-Key` headers, and no credentials.
  - A `RequestValidationError` handler that returns 400.
  - Request logging middleware that logs method, path, status and duration, with no headers and no body.
  - A lifespan hook that validates startup.

  Verify with tests:
  - A preflight from `http://localhost:4200` is allowed and one from `https://evil.example` is not.
  - Log output contains no question text or key.
- [x] 2.3 Implement `GET /healthz` → `{"status":"ok"}`, and `main()` running uvicorn on `0.0.0.0:$PORT` (default 8080). Verify with a test that `/healthz` returns 200, and by checking that `uv run agent-api` serves it on port 8080.

## 3. API key access and Swagger

- [x] 3.1 Implement the `X-API-Key` dependency in `auth.py`:
  - Use `APIKeyHeader` with `hmac.compare_digest` over every configured key.
  - Return 401 with a JSON `detail`.
  - Make it a no-op that logs a warning when `AUTH_DISABLED=true`.
  - Fail startup when no keys are configured and auth is not disabled.

  Verify with tests covering:
  - A missing key, a wrong key, and either of two rotated keys.
  - The disabled mode.
  - The startup failure.
- [x] 3.2 Split the routes into a public router (`/healthz`) and a protected router (`/sources`, `/chat`, `/models`) that uses the auth dependency. Set the app title, version and description so `/docs` is useful. Verify with tests:
  - `/docs` and `/openapi.json` return 200 without a key.
  - The OpenAPI schema declares the `APIKeyHeader` security scheme on the protected operations.

## 4. Protocol models and validation

- [x] 4.1 Implement the Pydantic models in `protocol.py`, mirroring `profile-lens/src/app/chat/infrastructure/chat-api/protocol.ts`:
  - `IngestRequest`, `IngestionStatus` and `ChatRequest`. `ChatRequest` adds an optional `model` field.
  - The stream event models.
  - Use `protocolVersion: Literal[1]` and `extra="ignore"`.
  - Use validators for `MAX_QUESTION_CHARS`, `MAX_SOURCES_PER_CHAT` and the history roles.

  Verify with tests that each of the following returns 400, not 422: `protocolVersion: 2`, a missing `question`, `kind: "document"`, an oversized question, and too many `sourceIds`.
- [x] 4.2 Document the `POST /chat` response in OpenAPI as `text/event-stream`, with a description listing the event types and an example transcript. Verify by inspecting `/openapi.json` in a test.

## 5. Source ingestion

- [x] 5.1 Implement the private-address guard and fetcher in `sources.py`:
  - Allow only `http` and `https`.
  - Resolve the host with `getaddrinfo` and reject private, loopback, link-local, reserved and multicast addresses.
  - Follow at most 3 redirects by hand, re-checking each hop.
  - Apply `FETCH_TIMEOUT_SECONDS`, cap downloads at 2 MB, and allow only HTML and text content types.

  Verify with unit tests that `127.0.0.1`, `10.0.0.5`, `169.254.169.254` and a redirect to a private host are all refused without a request being made.
- [x] 5.2 Implement extraction with BeautifulSoup (`html.parser`):
  - Strip `script`, `style` and `noscript`.
  - Capture the `<title>` and meta description.
  - Collapse whitespace and truncate to `MAX_SOURCE_CHARS`.

  Verify with unit tests on sample HTML, including the truncation case.
- [x] 5.3 Implement `SourceStore`, an in-memory LRU capped at 500 entries, and the routes:
  - `POST /sources` fetches synchronously and returns 202 with `ready` or `failed`. Non-http URLs return 400.
  - `GET /sources/{id}` returns `failed` for an unknown id, never 404.

  Verify with endpoint tests that use a monkeypatched fetcher for the ready, failed and unknown-id cases.

## 6. Model providers

- [x] 6.1 Implement the model registry in `models.py`:
  - Parse `provider:name` ids and build the allow-list, adding `echo:default` when `ENABLE_ECHO_MODEL=true`.
  - Map each provider to its key and check for the key.
  - Cache `init_chat_model(name, model_provider=…, max_tokens=MAX_OUTPUT_TOKENS, timeout=MODEL_TIMEOUT_SECONDS, max_retries=1)`.
  - Validate the default model at startup.

  Verify with tests that a default model with a missing key fails startup with a message naming the key, and that a model outside the allow-list is rejected.
- [x] 6.2 Implement `stream_reply(model_id, messages)`, which yields text pieces and then a final `finish_reason` (`stop` or `length`):
  - Extract text from string or list-of-blocks `content`.
  - Normalize the OpenAI, Anthropic and Gemini length reasons.
  - Implement the echo model as a pure async generator with `ECHO_DELAY_MS`.

  Verify with tests:
  - Echo output is deterministic and arrives in several pieces.
  - The content and finish-reason helpers handle sample chunk shapes from each provider.
- [x] 6.3 Implement `classify(exc)` following design §4. The resulting message is the class name only. Verify with unit tests using stub exceptions:
  - An exception with `status_code=429` maps to `rate_limited`.
  - One named `ResourceExhausted` maps to `rate_limited`.
  - One with a 503 status maps to `unavailable`.
  - A `TimeoutError` maps to `timeout`.
  - A `ValueError` maps to `internal`, with no traceback in the message.
- [x] 6.4 Implement `GET /models`, which lists the allowed models that have credentials (the echo model needs none) and flags the default, and never includes secrets. Verify with tests for two configured providers and one unconfigured provider.

## 7. Chat streaming endpoint

- [x] 7.1 Implement the prompt builder:
  - A system prompt with each source wrapped in `<source id url>` tags and marked as untrusted data.
  - History truncated to `MAX_HISTORY_MESSAGES`, oldest dropped first.
  - The question appended last.

  Verify with a test that 60 history messages are cut to the last 20.
- [x] 7.2 Implement `POST /chat` with the producer/queue/consumer loop from design §3. The stream sends, in order:
  1. `tool-start` and `tool-end` ("Reading <host>") when there are sources.
  2. The `text-delta` events.
  3. One `citation` per source (`sourceId`, `title`, `url`).
  4. `done`, carrying the finish reason.

  In addition:
  - Unknown or not-ready sources produce a single `source_unavailable` event.
  - Errors produce one classified `error` event.
  - The response headers are `Cache-Control: no-cache` and `X-Accel-Buffering: no`.
  - A disallowed `model` returns 400.

  Verify with stream tests using the echo model that check:
  - The event order, and that exactly one terminal event ends the stream.
  - The no-sources case.
  - The `source_unavailable` case.
  - The response headers.
- [x] 7.3 Add `: ping` keep-alives after 15 s of silence and cancellation on disconnect, which cancels the producer task in `finally`. Make the keep-alive interval configurable in tests. Verify with tests:
  - A slow stub model produces a `: ping` before its first delta.
  - Closing the client stream cancels the producer: a stub records its cancellation.
- [x] 7.4 Verify manually against real providers: run `uv run agent-api` with the local `.env`, ingest a public page through `/docs`, and stream `/chat` with each configured provider (`google_genai`, `openai`, `anthropic`) using the `model` field. If the spaced keys in the local `.env` are not read, fix them.

## 8. Docker and Cloud Run

- [x] 8.1 Add a multi-stage `Dockerfile` and a `.dockerignore`, following design §9. Verify all of the following:
  - `docker build -t agent-api .` succeeds.
  - `docker run -p 8080:8080 -e API_KEYS=dev -e ENABLE_ECHO_MODEL=true -e DEFAULT_MODEL=echo:default agent-api` serves `/healthz`.
  - `docker run --rm agent-api id -u` is not 0.
  - `docker run --rm agent-api ls -a /app` shows no `.env`.
- [x] 8.2 Add `deploy/cloudrun.sh` following design §10: it uses `set -euo pipefail`, reads the variables `PROJECT_ID`, `REGION` and `SERVICE`, and passes `--set-secrets` for `API_KEYS` and the provider keys. Verify that `bash -n deploy/cloudrun.sh` passes and that the script prints a usage message when `PROJECT_ID` is unset.
- [x] 8.3 Write the README sections:
  - Local run with uv.
  - Docker.
  - One-time GCP setup: APIs, secrets, IAM.
  - Deploy and rollback.
  - The full environment variable reference.

  Add a `.env.example` listing every setting, with no real values. Verify that each command in the README matches the scripts and that `.env.example` covers every `Settings` field.

## 9. k6 load testing

- [x] 9.1 Add `loadtest/k6/chat.js` following design §11:
  - `setup()` checks health and ingests one source.
  - The test sends `/chat` with `echo:default`, plus a check that a request without a key gets 401.
  - It defines the `smoke` and `load` profiles from `PROFILE` and the thresholds from design §11.

  Verify that `k6 run -e BASE_URL=http://localhost:8080 -e API_KEY=dev -e PROFILE=smoke loadtest/k6/chat.js` passes all thresholds against the local container. If k6 is not installed, run the same command through `docker run grafana/k6`.
- [x] 9.2 Document the k6 usage in the README: local and Docker commands, the profiles, and the need for `ENABLE_ECHO_MODEL=true` on the target. Verify that the documented command runs as written.

## 10. Integration check

- [x] 10.1 Run an end-to-end check with the frontend:
  1. Run the API locally with `AUTH_DISABLED=true`.
  2. Set `profile-lens/public/config.json` `apiBaseUrl` to `http://localhost:8080`, but don't commit that change.
  3. Ingest a public URL in the app and ask a question.
  4. Press Stop during a reply.

  Verify that the reply streams with a citation, and that Stop ends generation, which shows in the server log.
- [x] 10.2 Deploy to Cloud Run with `deploy/cloudrun.sh`. Verify that:
  - `/health` returns 200 (`/healthz` is reserved by the `*.run.app` front end) and `/docs` loads.
  - `POST /chat` without a key returns 401.
  - The k6 smoke test passes against the service URL, with echo enabled for the run.

## Workflow follow-up

- Frontend follow-up in profile-lens: decide between sending `X-API-Key` from config and using a same-origin proxy, then update its `assistant-backend` spec.
- Archive this change after implementation and review: run `openspec archive bootstrap-agent-api` from `agent-api`.
