#!/usr/bin/env bash
# Builds the Dockerfile with Cloud Build and deploys agent-api to Cloud Run.
# Secrets come from Secret Manager; see the README for the one-time setup.
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: PROJECT_ID=<gcp-project> [REGION=us-central1] [SERVICE=agent-api] deploy/cloudrun.sh

Optional settings:
  PROVIDERS        providers whose key secret to mount (default: "google_genai openai anthropic")
  DEFAULT_MODEL    default model id (default: google_genai:gemini-2.5-flash)
  ALLOWED_MODELS   comma-separated allow-list (default: the app's built-in list)
  CORS_ORIGINS     comma-separated browser origins (default: http://localhost:4200)
  ENABLE_ECHO_MODEL  true to enable echo:default, e.g. for a k6 run (default: false)
USAGE
  exit 2
}

[[ -n "${PROJECT_ID:-}" ]] || { echo "error: PROJECT_ID is not set" >&2; usage; }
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
