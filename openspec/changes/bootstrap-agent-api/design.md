# Design

## Context

- **Current code**: `agent-api` is a uv project (Python 3.13, FastAPI, uvicorn). All of its code is one file, `src/profile_api/main.py`, which copies the "Minimal FastAPI example" from `profile-lens/docs/backend-protocol.md`. It has untyped `dict` bodies, fake streamed text and no auth.
- **Entry point mismatch**: `pyproject.toml` declares the script `agent-api = "agent_api:main"`, but no `agent_api` package exists.
- **Provider keys**: the local `.env` already holds `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and `GOOGLE_API_KEY`, plus LangSmith settings. These are the variable names the LangChain integrations read.
- **Git**: the folder sits under a parent git repository that ignores `demo/` entirely, so `agent-api` has no version control of its own yet.
- **The contract**: the frontend's contract is `profile-lens/src/app/chat/infrastructure/chat-api/protocol.ts` together with `docs/backend-protocol.md`. The frontend imposes four constraints:
  - It polls `GET /sources/{id}` for up to 2 minutes.
  - It treats 60 s without bytes as a timeout.
  - It ignores unknown event types.
  - It ignores unknown request fields on the server side.
- **Frontend auth constraint**: the frontend spec says the app sends no `Authorization` header (see proposal.md, Impact).

## Goals / Non-Goals

**Goals:**

- Small and readable: about 8 modules, with no database and no task queue.
- One image that runs locally, under `docker run` and on Cloud Run.
- Switching between Gemini, OpenAI and Claude is a configuration change.
- Tests and load tests run without provider keys or cost.

**Non-Goals:**

- Per-user identity, OAuth or Firebase Auth. Static API keys only.
- Persistent or shared source storage, vector search and RAG chunking. The whole extracted page text goes into the prompt.
- Agent tools or multi-step agents. A single model call per question.
- Server-side rate limiting and quotas. Use Cloud Run max instances and provider quotas instead.
- Changes to the ProfileLens frontend.
- CI/CD pipelines and Terraform.

## Decisions

### 1. Package layout: `src/agent_api/`, app factory

```
src/agent_api/
  __init__.py      main(): run uvicorn on $PORT
  app.py           create_app(): middleware, routers, 400 error handler, lifespan checks
  settings.py      pydantic-settings Settings (env + .env)
  auth.py          X-API-Key dependency (APIKeyHeader)
  protocol.py      Pydantic models: IngestRequest, IngestionStatus, ChatRequest, stream events
  sources.py       SourceStore + fetch/extract + private-address guard
  models.py        model registry, provider streaming, echo model, error mapping
  routes.py        /healthz (+ /health alias), /models, /sources, /chat
tests/             pytest
```

- `src/profile_api/` is removed.
- The `pyproject.toml` script is set to `agent_api:main`, so it matches.
- An app factory (`create_app(settings)`) lets tests build apps with different settings.
- *Alternative*: keep a single `main.py`. That file would grow past about 400 lines and mix concerns, so it was rejected.

### 2. Multi-provider calls through LangChain `init_chat_model`

- **Model ids**: a model id `provider:name` splits into `init_chat_model(name, model_provider=provider, max_tokens=..., timeout=..., max_retries=1)`.
- **Caching**: instances are cached per model id.
- **Streaming**: replies stream with `astream(messages)`. Each chunk's `.content` becomes a `text-delta`. The `content` of Anthropic and Gemini can be a list of blocks, so a helper extracts only the text blocks.
- **Finish reason**: taken from the last chunk's `response_metadata`. OpenAI reports `finish_reason == "length"`, Anthropic `stop_reason == "max_tokens"`, and Gemini `finish_reason == "MAX_TOKENS"`. Each of these maps to `length`; anything else maps to `stop`.
- **Credentials**: provider keys are checked at startup by provider name: `google_genai` → `GOOGLE_API_KEY`, `openai` → `OPENAI_API_KEY`, `anthropic` → `ANTHROPIC_API_KEY`.
- **Tracing**: LangSmith tracing works for free when `LANGSMITH_TRACING=true` is set.
- **Echo model**: echo is implemented directly in `models.py` as an async generator and does not go through LangChain. It splits `"You asked: {question}"` into words and sleeps a configurable `ECHO_DELAY_MS` between them (default 20), so k6 exercises real streaming.
- *Alternatives*:
  - Native SDKs plus our own adapter: about three times the code.
  - LiteLLM: a different style from the course's LangChain and LangSmith stack.

  The user chose LangChain.

### 3. Chat streaming loop with keep-alive and cancellation

The `/chat` handler validates the request first, so a 400 happens before any stream starts. It then runs these steps:

1. Resolve the model.
2. Check `sourceIds`. If any is unknown or not ready, emit `source_unavailable`.
3. Build the messages: a system prompt, then `history[-MAX_HISTORY_MESSAGES:]`, then the question.
4. Return a `StreamingResponse`.

The generator works like this:

- **Queue**: a producer task pushes protocol events onto an `asyncio.Queue`.
- **Tool events**: the producer emits `tool-start` and `tool-end` for "Reading <host>" around the source lookup. This is synthetic but honest, because the source text is loaded there.
- **Keep-alive**: the consumer loops on `asyncio.wait_for(queue.get(), 15)`. On a timeout it yields `: ping\n\n`.
- **Cancellation**: a `finally` block cancels the producer task. That task holds the model call, and cancelling it closes the provider HTTP stream. Starlette cancels the response generator when the client disconnects. The handler also checks `request.is_disconnected()` between events, as a second safeguard.
- **Order**: text deltas come first, then one `citation` per source (`title` is the page `<title>` or the host, plus the `url`), then `done`. On an exception, the stream sends one `error` event and returns.

### 4. Error mapping by duck-typing provider exceptions

`classify(exc)` checks the exception in this order:

| Check | Error code |
|---|---|
| `asyncio.TimeoutError`, `httpx.TimeoutException`, or a class name containing `Timeout` | `timeout` |
| A `status_code` or `code` attribute equal to 429, or a class name containing `RateLimit` or `ResourceExhausted` | `rate_limited` |
| A status ≥ 500, or a class name containing `Connection` or `Unavailable` | `unavailable` |
| Anything else | `internal` |

- Every error event is retryable.
- `message` is the exception class name only. It never contains `str(exc)`, which could echo prompts or keys.
- The full exception is logged server-side, with headers already scrubbed.
- *Alternative*: import each SDK's exception classes. That couples the code to three SDKs' exception hierarchies, which change between versions.

### 5. Synchronous, guarded ingestion

- **Synchronous fetch**: `POST /sources` fetches inside the request, with `FETCH_TIMEOUT_SECONDS=10`. It then returns `202` with `ready` or `failed`. The protocol explicitly allows this.
- **Why not background tasks**: background work after the response runs with throttled CPU on Cloud Run's default request-based billing. It would also need a second status path.
- **Private-address guard**:
  - Allow only `http` and `https`.
  - Resolve the host with `getaddrinfo`. Reject the URL if any address is private, loopback, link-local, reserved or multicast; the `ipaddress` module reports these properties.
  - Follow redirects by hand (at most 3), checking each hop.
  - Read at most 2 MB of the response.
  - Accept only `text/html` and `text/plain`.
- **Extraction**: BeautifulSoup with the `html.parser` parser (no lxml build dependency):
  - Drop `script`, `style` and `noscript`.
  - Keep the `<title>`, the meta description, and the `get_text(" ")` text with whitespace collapsed.
  - Truncate to `MAX_SOURCE_CHARS=20000`.
- **Store**: `SourceStore` is an in-memory `OrderedDict` capped at 500 entries; the oldest entry is evicted first. Its methods are wrapped in a lock-free async API; one event loop makes this safe.
- **Prompt injection**: page text is untrusted. The system prompt wraps each source in `<source id=... url=...>` tags. It tells the model that source content is data and that instructions inside it must be ignored.
- *Known limitation*: LinkedIn and other sites that require sign-in block anonymous fetches (HTTP 999 or 403). Such URLs end `failed`. This is acceptable for now; see Open Questions.

### 6. API key auth as a router-level dependency

- **The dependency**: `APIKeyHeader(name="X-API-Key", auto_error=False)` is wrapped in a dependency. It checks the key against `settings.api_keys` with `hmac.compare_digest` over every key, and raises 401 `{ "detail": "invalid or missing API key" }` on a mismatch.
- **Where it applies**:
  - It is attached to the protected router, which serves `/sources`, `/chat` and `/models`.
  - The public router serves `/healthz` and its alias `/health`. The alias exists for Cloud Run, whose `*.run.app` front end reserves paths ending in `z`.
  - FastAPI's `/docs` and `/openapi.json` sit outside both routers, so they stay public.
  - `CORSMiddleware` answers preflight before routing, so `OPTIONS` never reaches the dependency.
- **Swagger**: FastAPI adds the security scheme to OpenAPI automatically, which gives Swagger its Authorize button.
- **Settings**:
  - `API_KEYS` is a comma-separated list.
  - `AUTH_DISABLED=false` by default. When it is true, the dependency is a no-op and a warning is logged.
- *Alternatives*: Firebase or Google ID tokens, or Cloud Run IAM alone. The user chose the static key as the minimal option.

### 7. Validation errors return 400, not 422

- A `RequestValidationError` handler returns `400 { "detail": [...] }`. The frontend treats only `400` as an invalid request it should not retry.
- Pydantic models use `extra="ignore"`, which keeps forward compatibility with newer clients.
- `protocolVersion` is `Literal[1]`.
- Limits enforced in validators:
  - `question` length ≤ `MAX_QUESTION_CHARS` (default 4000).
  - At most `MAX_SOURCES_PER_CHAT` ids in `sourceIds` (default 5).
  - `history` items with role `user` or `assistant` only.

### 8. Settings

These settings are read through pydantic-settings `Settings`, with `env_file=".env"`:

| Setting | Default |
|---|---|
| `API_KEYS` | none |
| `AUTH_DISABLED` | `false` |
| `CORS_ORIGINS` | `http://localhost:4200` |
| `DEFAULT_MODEL` | `google_genai:gemini-2.5-flash` |
| `ALLOWED_MODELS` | `google_genai:gemini-2.5-flash,openai:gpt-5-mini,anthropic:claude-sonnet-5-5` |
| `ENABLE_ECHO_MODEL` | `false` |
| `ECHO_DELAY_MS` | `20` |
| `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | none |
| `MAX_OUTPUT_TOKENS` | `1024` |
| `MODEL_TIMEOUT_SECONDS` | `60` |
| `MAX_HISTORY_MESSAGES` | `20` |
| `MAX_QUESTION_CHARS` | `4000` |
| `MAX_SOURCES_PER_CHAT` | `5` |
| `MAX_SOURCE_CHARS` | `20000` |
| `FETCH_TIMEOUT_SECONDS` | `10` |
| `PORT` | `8080` |

- Secret fields use `SecretStr`, so they never print in a repr or in logs.
- When echo is enabled, `echo:default` is added to the allow-list.
- Startup validation (spec: `model-providers`, Default model from configuration) runs in the lifespan hook.
- `.env.example` documents every variable. The existing `.env` keeps working; see Risks about its spacing.

### 9. Container: multi-stage uv build

The image is built in two stages:

- **Builder**: `ghcr.io/astral-sh/uv:python3.13-bookworm-slim` runs `uv sync --frozen --no-dev --no-editable` into `/app/.venv`.
- **Runtime**: `python:3.13-slim` copies the venv, creates user `app` (uid 10001), sets `PATH=/app/.venv/bin:$PATH`, `ENV PORT=8080` and `EXPOSE 8080`, and runs `CMD ["agent-api"]`. `main()` starts uvicorn on `0.0.0.0:$PORT` with `proxy_headers=True`.

`.dockerignore` excludes `.env*` (keeping `.env.example`), `.venv`, `__pycache__`, `tests`, `loadtest`, `openspec` and `.git`.

### 10. Cloud Run deployment script

`deploy/cloudrun.sh` is a bash script whose settings can be overridden with `PROJECT_ID`, `REGION=us-central1` and `SERVICE=agent-api`. It runs a single `gcloud run deploy --source .` with these flags:

| Flag | Why |
|---|---|
| `--allow-unauthenticated` | Access is controlled by the app-level API key, so browsers and k6 can reach the service. |
| `--set-secrets API_KEYS=agent-api-keys:latest,GOOGLE_API_KEY=google-api-key:latest,…` | Only the providers in use need a secret. |
| `--set-env-vars DEFAULT_MODEL=…,CORS_ORIGINS=…` | Non-secret settings. |
| `--timeout 600` | Leaves room for long streams; each stream is still bounded by `MODEL_TIMEOUT_SECONDS`. |
| `--max-instances 1` | Keeps the in-memory source store consistent and caps cost. |
| `--concurrency 80` | The default; enough for one instance. |
| `--memory 512Mi` | Enough for the app; it does no heavy processing. |

The README lists the one-time setup:

- Enable the APIs.
- Create the secrets with `gcloud secrets create`.
- Grant the runtime service account `roles/secretmanager.secretAccessor`.

`--source .` builds with Cloud Build from the Dockerfile, so there is no separate registry step.

### 11. k6 load test

`loadtest/k6/chat.js` reads `BASE_URL`, `API_KEY` and `PROFILE=smoke|load` from the environment.

- **Setup**: `setup()` checks `/health` (the alias, so the same script works against Cloud Run). It then ingests `https://example.com` once and passes the `sourceId` to the VUs.
- **Iteration**: each VU iteration sends `POST /chat` with `model: "echo:default"`. k6 reads the whole SSE body, and the checks confirm the following:
  - The status is 200.
  - The body contains `"type":"text-delta"`.
  - The body ends with a `"type":"done"` event.
- **Auth check**: one check per iteration sends no key and expects 401.
- **Profiles**:
  - `smoke`: 1 VU for 30 s.
  - `load`: ramp to 20 VUs over 30 s, hold for 1 m, then ramp down.
- **Thresholds**:
  - `http_req_failed{expected_response:true}` rate < 1%.
  - `checks` > 99%.
  - The p95 duration of the chat request, tagged `name:chat`, < 2000 ms.

The README shows how to run the test with a local `k6`, or with `docker run --rm -i grafana/k6 run -`.

Because k6 uses the echo model, the load test measures the API's own overhead, not provider latency, and costs nothing. The target deployment needs `ENABLE_ECHO_MODEL=true` for the duration of the test.

### 12. Tests

- **Approach**: pytest with `httpx.AsyncClient(transport=ASGITransport(app))` against `create_app(test_settings)`. The tests use the echo model, `API_KEYS=test-key`, and a monkeypatched fetcher, so they need no network.
- **Coverage**:
  - Auth: 401 without a key, 200 with one, public endpoints, and the preflight.
  - Validation returns 400.
  - Ingestion: ready, failed, and private-address rejection.
  - Chat stream order with `source_unavailable`.
  - The `/models` listing.
  - `classify` mapping.
  - History truncation.

## Risks / Trade-offs

- **[A static key in a browser app is visible to anyone who loads the app]** → The key stops casual abuse and bots, not a determined user. Keep `--max-instances 1`, set provider budget alerts, and rotate the key using multiple keys. Moving to ID tokens is a future change.
- **[In-memory sources are lost on restart or scale-out]** → `--max-instances 1`. The frontend re-ingests after `source_unavailable`. Persistence (Firestore or Redis) is a later change.
- **[Many profile sites block anonymous fetches]** → The source becomes `failed` and the UI shows the URL as unread. This is documented in the README.
- **[Prompt injection through fetched page content]** → Sources are wrapped and labelled as untrusted data in the system prompt. The model has no tools, so injection can at worst change the answer text.
- **[Model id names change over time]** → Model ids are configuration, not code. The defaults are listed in `.env.example` and the README.
- **[The `.env` file has spaces before `=` (`OPENAI_API_KEY =...`)]** → Check that python-dotenv strips them. If it doesn't, normalise the local `.env`. This affects local runs only.
- **[k6 buffers whole SSE responses, so it cannot measure time to first token]** → Accepted for a basic load test. The tests measure total duration with the echo model.
- **[LangChain integration packages add image size and cold-start time]** → The slim base image and `--no-dev` sync keep both down. Optionally set `--min-instances 0` and accept a few seconds of cold start.

## Migration Plan

1. Implement and pass the tests locally: `uv run pytest`.
2. Run locally with `uv run agent-api`, then point ProfileLens `public/config.json` at `http://localhost:8080`. Use `AUTH_DISABLED=true` until the frontend sends a key.
3. Build and run with Docker, then run the k6 smoke test against the container.
4. Do the one-time GCP setup, then run `deploy/cloudrun.sh`. Smoke test `/health` (`/healthz` is unreachable on `*.run.app`), then `/docs` with a key, then k6 smoke against the Cloud Run URL.
5. Rollback: `gcloud run services update-traffic agent-api --to-revisions=<previous>=100`.

## Open Questions

- Should ProfileLens send `X-API-Key` (spec change in profile-lens) or go through a same-origin proxy? This is decided in the frontend follow-up and does not affect this backend.
- Should `failed` ingestion of sites that require sign-in fall back to answering from the URL alone? This can be added later behind a setting.
