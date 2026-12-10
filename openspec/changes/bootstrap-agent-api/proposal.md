# Proposal

## Why

The ProfileLens Angular app (`../profile-lens`) defines a framework-neutral backend protocol (v1: `POST /sources`, `GET /sources/{id}`, `POST /chat` with SSE). Until a backend implements it, the app runs only in mock mode. `agent-api` holds a one-file FastAPI stub that streams canned text. It has no real model, no access control, no API docs and no way to deploy, and its `pyproject.toml` entry point (`agent_api:main`) does not match its package (`profile_api`). This change turns it into a small, deployable backend that answers questions about a profile with a real LLM. The model can be Gemini, OpenAI or Claude.

## What Changes

- Implement protocol v1 from `profile-lens/docs/backend-protocol.md`, with typed request and response models:
  - Synchronous URL ingestion that fetches and extracts page text, with an in-memory source store.
  - Streamed chat replies built from real model output, with citations, `: ping` keep-alives, cancellation when the client disconnects, and classified error events.
- Add a provider-agnostic model layer, so one setting switches between Gemini, OpenAI and Anthropic Claude:
  - Built on LangChain `init_chat_model`.
  - Models are allow-listed.
  - The model can be chosen per request (optional) or by the server default.
  - A keyless `echo` model serves tests and load tests.
- Protect the API endpoints with a static API key in the `X-API-Key` header, accepting several keys at once so they can be rotated. Health and API docs stay public.
- Publish interactive Swagger UI (`/docs`) and the OpenAPI schema, with an Authorize button for the API key.
- Read all configuration from environment variables (models, API keys, CORS origins, limits), with a `.env` for local development. Provider keys stay server-side.
- Add a Dockerfile (Python 3.13 + uv, non-root, listens on `$PORT`), a `.dockerignore`, and a Cloud Run deployment script that injects secrets from Secret Manager.
- Add a basic k6 load test (smoke and load profiles) that runs against the `echo` model, with latency and error-rate thresholds.
- Restructure the package as `src/agent_api/` so it matches the project name and entry point, and add pytest tests.

## Capabilities

### New Capabilities

- `profile-chat-api`: the ProfileLens protocol v1 endpoints. It covers source ingestion and status, streamed chat replies, stream events, error classification, keep-alive and cancellation.
- `model-providers`: choosing and calling an LLM across Gemini, OpenAI and Anthropic. It covers the default and per-request model, the allow-list, model discovery, and the keyless echo model.
- `api-access`: who can call the API. It covers API-key protection, public endpoints, CORS, and the interactive API documentation.
- `service-runtime`: how the service runs and is operated. It covers environment configuration, health checks, the container contract (`$PORT`, no secrets in the image) and request limits.

### Modified Capabilities

None. This is the first OpenSpec change in `agent-api`.

## Impact

- **Code**: replaces `src/profile_api/` with `src/agent_api/` (app factory, routers, settings, auth, model layer, ingestion). Fixes the `pyproject.toml` entry point.
- **Dependencies**:
  - Runtime: `langchain`, `langchain-google-genai`, `langchain-openai`, `langchain-anthropic`, `pydantic-settings`, `httpx`, `beautifulsoup4`.
  - Development: `pytest` and `pytest-asyncio`.
  - k6 is an external CLI, not a Python dependency.
- **New files**: `Dockerfile`, `.dockerignore`, `.gitignore`, `.env.example`, `deploy/cloudrun.sh`, `loadtest/k6/*.js`, `tests/`, and the README.
- **Frontend (follow-up, out of scope)**: ProfileLens's `assistant-backend` spec says the app sends no `Authorization` header and no credentials. To call the protected API from the browser, that frontend change has two options:
  - Send `X-API-Key` from config. The key is then visible to anyone who can load the app, and the spec has to change.
  - Call the API through a same-origin proxy that adds the key.

  Until then, the frontend can use mock mode, or call a local server started with `AUTH_DISABLED=true`.
- **Ops**: needs a GCP project with Cloud Run, Artifact Registry, Cloud Build and Secret Manager enabled. Sources are stored in memory, so they are lost on restart and are not shared across instances. The frontend already recovers by re-ingesting after `source_unavailable`.
