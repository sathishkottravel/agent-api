# agent-api

A small backend for the ProfileLens app. It implements ProfileLens backend protocol v1
(`profile-lens/docs/backend-protocol.md`):

- `POST /sources` reads a profile URL and stores its text in memory.
- `GET /sources/{sourceId}` returns the ingestion status.
- `POST /chat` streams an answer as Server-Sent Events, from Gemini, OpenAI or Claude.

It also has `GET /models`, `GET /healthz` (alias `GET /health`; use the alias on Cloud Run, whose `*.run.app` front end reserves paths ending in `z`), and Swagger UI at `/docs`.

Everything except `/healthz`, `/health`, `/docs` and `/openapi.json` needs an `X-API-Key` header.

## Run locally with uv

Requires Python 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env          # then set API_KEYS and at least the default model's provider key
uv sync
uv run agent-api              # serves http://localhost:8080
uv run pytest                 # tests need no network and no provider keys
```

Open <http://localhost:8080/docs>, click **Authorize**, enter one of your `API_KEYS`, and try
`POST /sources` then `POST /chat`.

From the command line:

```bash
curl -s -H 'X-API-Key: dev' -H 'Content-Type: application/json' \
  -d '{"protocolVersion":1,"kind":"url","url":"https://example.com"}' localhost:8080/sources
# -> {"sourceId":"src_…","status":"ready"}

curl -N -H 'X-API-Key: dev' -H 'Content-Type: application/json' \
  -d '{"protocolVersion":1,"conversationId":"c1","question":"What is this page?","sourceIds":["src_…"],"history":[],"attempt":1}' \
  localhost:8080/chat
```

`POST /chat` also takes an optional `model` field, for example `"model": "openai:gpt-5-mini"`.
The model must be in `ALLOWED_MODELS` and its provider must have a key, otherwise the request
gets a 400. ProfileLens omits the field and gets `DEFAULT_MODEL`.

To point ProfileLens at a local server, set `profile-lens/public/config.json` to
`{ "apiBaseUrl": "http://localhost:8080" }`. The app sends no API key yet, so start the API with
`AUTH_DISABLED=true` for that.

Here ProfileLens runs against a local agent-api with `anthropic:claude-sonnet-5-5`. The source is
`https://karpathy.ai/` (one of the app's sample profiles), and the question is "Give me a short
profile summary of this person.":

![ProfileLens chat with a profile summary streamed from agent-api](docs/images/chat-profile-summary.png)

Some sites, such as LinkedIn, block anonymous fetches. Their sources end as `failed`, and the
app shows the URL as unread.

## Docker

```bash
docker build -t agent-api .
docker run --rm -p 8080:8080 -e API_KEYS=dev -e ENABLE_ECHO_MODEL=true -e DEFAULT_MODEL=echo:default agent-api
```

To use a real provider, pass its key, for example `-e GOOGLE_API_KEY=…`, or `--env-file .env`.
The image never contains a `.env`, and it runs as a non-root user on `$PORT` (default 8080).

## Deploy to Google Cloud Run

### One-time setup

Fill in the values at the top of `deploy/gcp-setup.sh` (blank secrets are prompted for, hidden)
and run `bash deploy/gcp-setup.sh`. It is safe to re-run. The manual equivalent:

```bash
export PROJECT_ID=my-project REGION=us-central1
gcloud config set project "$PROJECT_ID"

# 1. APIs
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com secretmanager.googleapis.com

# 2. Secrets: the API keys (comma-separated) and one key per provider you use
printf '%s' 'key-one,key-two' | gcloud secrets create agent-api-keys --data-file=-
printf '%s' "$GOOGLE_API_KEY"    | gcloud secrets create google-api-key --data-file=-
printf '%s' "$OPENAI_API_KEY"    | gcloud secrets create openai-api-key --data-file=-
printf '%s' "$ANTHROPIC_API_KEY" | gcloud secrets create anthropic-api-key --data-file=-

# 3. IAM: let the runtime service account read the secrets
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role=roles/secretmanager.secretAccessor
```

### Deploy

```bash
PROJECT_ID=my-project deploy/cloudrun.sh
```

The script builds the Dockerfile with Cloud Build (`gcloud run deploy --source .`). It mounts the
secrets and sets `--max-instances 1`, `--timeout 600`, `--concurrency 80` and `--memory 512Mi`.
You can override these variables:

| Variable | Default |
|---|---|
| `REGION` | `us-central1` |
| `SERVICE` | `agent-api` |
| `PROVIDERS` | `google_genai openai anthropic` (which provider key secrets to mount) |
| `DEFAULT_MODEL` | `google_genai:gemini-2.5-flash` |
| `ALLOWED_MODELS` | the app's built-in list |
| `CORS_ORIGINS` | `http://localhost:4200` |
| `ENABLE_ECHO_MODEL` | `false` |
| `CHAT_RATE_LIMIT_PER_MINUTE` | the app's default (20) |

If you use only some providers, set `PROVIDERS`, for example `PROVIDERS=anthropic`.

To rotate an API key, add the new key to the `agent-api-keys` secret next to the old one, and
redeploy. Then move clients to the new key, remove the old one, and redeploy again.

Sources live in memory, so a restart loses them. ProfileLens recovers by ingesting the URL again
after a `source_unavailable` error.

### Rollback

```bash
gcloud run revisions list --service agent-api --region "$REGION"
gcloud run services update-traffic agent-api --region "$REGION" --to-revisions=<previous-revision>=100
```

## Load testing with k6

`loadtest/k6/chat.js` checks `/health`, ingests `https://example.com` once, then streams
`POST /chat` with the keyless `echo:default` model. Each iteration also checks that a request
without a key gets 401. The test measures the API's own overhead, not provider latency, and
costs nothing.

**The target must run with `ENABLE_ECHO_MODEL=true` and `CHAT_RATE_LIMIT_PER_MINUTE=0`**, otherwise
the chat calls get 429s. On Cloud Run, deploy with
`ENABLE_ECHO_MODEL=true CHAT_RATE_LIMIT_PER_MINUTE=0 deploy/cloudrun.sh` for the test, then deploy
again without them.

| `PROFILE` | Shape |
|---|---|
| `smoke` (default) | 1 VU for 30 s |
| `load` | ramp to 20 VUs over 30 s, hold 1 min, ramp down over 15 s |

Thresholds: failed requests under 1%, checks over 99%, and chat p95 duration under 2 s.

Start a local target (environment variables override `.env`, so this turns key checks on even when
`.env` has `AUTH_DISABLED=true`):

```bash
PORT=8080 API_KEYS=dev AUTH_DISABLED=false ENABLE_ECHO_MODEL=true CHAT_RATE_LIMIT_PER_MINUTE=0 uv run agent-api
```

With a local k6:

```bash
k6 run -e BASE_URL=http://localhost:8080 -e API_KEY=dev -e PROFILE=smoke loadtest/k6/chat.js
```

With Docker (`host.docker.internal` reaches a server on your machine):

```bash
docker run --rm -i grafana/k6 run -e BASE_URL=http://host.docker.internal:8080 \
  -e API_KEY=dev -e PROFILE=smoke - < loadtest/k6/chat.js
```

## Configuration

Every setting is an environment variable. A local `.env` file is read too, and environment
variables override it. Invalid values stop startup with the setting's name.
`.env.example` lists them all.

| Variable | Default | Meaning |
|---|---|---|
| `API_KEYS` | (none) | Comma-separated valid `X-API-Key` values. Required unless `AUTH_DISABLED=true`. |
| `AUTH_DISABLED` | `false` | Local development only: no key needed. A warning is logged at startup. |
| `CORS_ORIGINS` | `http://localhost:4200` | Comma-separated allowed browser origins. |
| `DEFAULT_MODEL` | `google_genai:gemini-2.5-flash` | Model for requests without `model`. Must be allowed and have a key. |
| `ALLOWED_MODELS` | `google_genai:gemini-2.5-flash,openai:gpt-5-mini,anthropic:claude-sonnet-5-5` | Comma-separated allow-list. |
| `ENABLE_ECHO_MODEL` | `false` | Adds the keyless `echo:default` model. |
| `ECHO_DELAY_MS` | `20` | Delay between echo words. |
| `GOOGLE_API_KEY` | (none) | Key for `google_genai:` models. |
| `OPENAI_API_KEY` | (none) | Key for `openai:` models. |
| `ANTHROPIC_API_KEY` | (none) | Key for `anthropic:` models. |
| `MAX_OUTPUT_TOKENS` | `1024` | Output token limit per reply. |
| `MODEL_TIMEOUT_SECONDS` | `60` | Timeout of each model call. |
| `CHAT_RATE_LIMIT_PER_MINUTE` | `20` | `POST /chat` requests per minute per API key (per client IP with `AUTH_DISABLED=true`). More get a 429. `0` disables the limit. |
| `MAX_HISTORY_MESSAGES` | `20` | History messages kept, most recent first. |
| `MAX_QUESTION_CHARS` | `4000` | Longer questions get a 400. |
| `MAX_SOURCES_PER_CHAT` | `5` | More `sourceIds` get a 400. |
| `MAX_SOURCE_CHARS` | `20000` | Extracted page text is truncated to this length. |
| `FETCH_TIMEOUT_SECONDS` | `10` | Timeout of a page fetch, redirects included. |
| `KEEPALIVE_SECONDS` | `15` | Silence before a `: ping` keep-alive on a chat stream. |
| `PORT` | `8080` | Listening port. |

Set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` in the process environment to trace model
calls in LangSmith.
