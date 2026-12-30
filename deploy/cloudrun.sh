#!/usr/bin/env bash
# Builds the Dockerfile with Cloud Build and deploys agent-api to Cloud Run.
# Secrets come from Secret Manager; see the README for the one-time setup.
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: PROJECT_ID=<gcp-project> [REGION=us-central1] [SERVICE=agent-api] deploy/cloudrun.sh
       (any of these settings can also be set in deploy/gcp-setup.env)

Optional settings:
  PROVIDERS        providers whose key secret to mount (default: "google_genai openai anthropic")
  DEFAULT_MODEL    default model id (default: google_genai:gemini-2.5-flash)
  ALLOWED_MODELS   comma-separated allow-list (default: the app's built-in list)
  CORS_ORIGINS     comma-separated browser origins (default: http://localhost:4200)
  ENABLE_ECHO_MODEL  true to enable echo:default, e.g. for a k6 run (default: false)
  CHAT_RATE_LIMIT_PER_MINUTE  chat requests per minute per API key, 0 for no limit (default: 20)
USAGE
  exit 2
}

# Non-secret settings may come from deploy/gcp-setup.env (shared with gcp-setup.sh).
# Only the names below are read; the key values in that file are never used here, because
# the keys reach Cloud Run through Secret Manager. Environment variables win over the file.
ENV_FILE="$(dirname "$0")/gcp-setup.env"
SETTINGS="PROJECT_ID REGION SERVICE PROVIDERS DEFAULT_MODEL ALLOWED_MODELS CORS_ORIGINS ENABLE_ECHO_MODEL CHAT_RATE_LIMIT_PER_MINUTE"
if [[ -f "${ENV_FILE}" ]]; then
  while IFS='=' read -r key value || [[ -n "${key}" ]]; do   # also reads a last line without a newline
    [[ " ${SETTINGS} " == *" ${key} "* ]] || continue     # skip secrets, comments, unknown names
    [[ -n "${!key:-}" ]] && continue
    value="${value%$'\r'}"; value="${value#\'}"; value="${value%\'}"; value="${value#\"}"; value="${value%\"}"
    export "${key}=${value}"
  done < "${ENV_FILE}"
fi

[[ -n "${PROJECT_ID:-}" ]] || { echo "error: PROJECT_ID is not set" >&2; usage; }

# Git Bash on Windows: the gcloud shell wrapper needs a real Python, so use the SDK's bundled one.
if [[ -z "${CLOUDSDK_PYTHON:-}" ]] && gcloud_bin="$(command -v gcloud 2>/dev/null)"; then
  bundled="$(dirname "${gcloud_bin}")/../platform/bundledpython/python.exe"
  [[ -x "${bundled}" ]] && export CLOUDSDK_PYTHON="${bundled}"
fi
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-agent-api}"
PROVIDERS="${PROVIDERS:-google_genai openai anthropic}"
DEFAULT_MODEL="${DEFAULT_MODEL:-google_genai:gemini-2.5-flash}"
CORS_ORIGINS="${CORS_ORIGINS:-http://localhost:4200}"
ENABLE_ECHO_MODEL="${ENABLE_ECHO_MODEL:-false}"

# Secret Manager secret names, mounted as environment variables.
secrets="API_KEYS=agent-api-keys:latest"
for provider in ${PROVIDERS}; do
  case "${provider}" in
    google_genai) secrets+=",GOOGLE_API_KEY=google-api-key:latest" ;;
    openai)       secrets+=",OPENAI_API_KEY=openai-api-key:latest" ;;
    anthropic)    secrets+=",ANTHROPIC_API_KEY=anthropic-api-key:latest" ;;
    *) echo "error: unknown provider '${provider}'" >&2; exit 2 ;;
  esac
done

# '^|^' makes '|' the list delimiter, so comma-separated values survive.
env_vars="^|^DEFAULT_MODEL=${DEFAULT_MODEL}|CORS_ORIGINS=${CORS_ORIGINS}|ENABLE_ECHO_MODEL=${ENABLE_ECHO_MODEL}"
if [[ -n "${ALLOWED_MODELS:-}" ]]; then
  env_vars+="|ALLOWED_MODELS=${ALLOWED_MODELS}"
fi
if [[ -n "${CHAT_RATE_LIMIT_PER_MINUTE:-}" ]]; then
  env_vars+="|CHAT_RATE_LIMIT_PER_MINUTE=${CHAT_RATE_LIMIT_PER_MINUTE}"
fi

cd "$(dirname "$0")/.."
gcloud run deploy "${SERVICE}" \
  --project "${PROJECT_ID}" \
  --region "${REGION}" \
  --source . \
  --allow-unauthenticated \
  --set-secrets "${secrets}" \
  --set-env-vars "${env_vars}" \
  --timeout 600 \
  --max-instances 1 \
  --concurrency 80 \
  --memory 512Mi

echo "Deployed. URL: $(gcloud run services describe "${SERVICE}" --project "${PROJECT_ID}" --region "${REGION}" --format 'value(status.url)')"
