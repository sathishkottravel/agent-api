#!/usr/bin/env bash
# One-time Google Cloud setup for agent-api: enables the APIs, stores the secrets
# in Secret Manager and grants the IAM roles that deploy/cloudrun.sh relies on.
# Safe to re-run: existing secrets get a new version, role bindings are idempotent.
set -euo pipefail

# Put your values in deploy/gcp-setup.env (gitignored, never uploaded), e.g.:
#   PROJECT_ID='my-project'
#   AGENT_API_KEYS='key-one,key-two'
#   GOOGLE_API_KEY='...'
# Environment variables win over that file; anything still empty below is prompted for.
ENV_FILE="$(dirname "$0")/gcp-setup.env"
if [[ -f "${ENV_FILE}" ]]; then
  while IFS='=' read -r key value || [[ -n "${key}" ]]; do   # also reads a last line without a newline
    [[ "${key}" =~ ^[A-Z_]+$ ]] || continue               # skip comments and blank lines
    [[ -n "${!key:-}" ]] && continue                      # keep values from the environment
    value="${value%$'\r'}"; value="${value#\'}"; value="${value%\'}"; value="${value#\"}"; value="${value%\"}"
    export "${key}=${value}"
  done < "${ENV_FILE}"
fi

# ============================ DEFAULTS (no secrets here) ======================
PROJECT_ID="${PROJECT_ID:-}"                # e.g. my-gcp-project (required)
REGION="${REGION:-us-central1}"
# Providers whose key you will store; must match PROVIDERS for deploy/cloudrun.sh.
PROVIDERS="${PROVIDERS:-google_genai openai anthropic}"

# Secret values: set them in gcp-setup.env, never in this file. Empty ones are prompted for (input hidden).
AGENT_API_KEYS="${AGENT_API_KEYS:-}"        # comma-separated client keys, e.g. key-one,key-two
GOOGLE_API_KEY="${GOOGLE_API_KEY:-}"
OPENAI_API_KEY="${OPENAI_API_KEY:-}"
ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY:-}"
# Service settings such as CORS_ORIGINS and DEFAULT_MODEL are not secrets: deploy/cloudrun.sh
# reads them from gcp-setup.env and sets them as plain environment variables on Cloud Run.
# ==============================================================================

[[ -n "${PROJECT_ID}" ]] || { echo "error: set PROJECT_ID at the top of $0 or in the environment" >&2; exit 2; }

# Git Bash on Windows: the gcloud shell wrapper needs a real Python, so use the SDK's bundled one.
if [[ -z "${CLOUDSDK_PYTHON:-}" ]] && gcloud_bin="$(command -v gcloud 2>/dev/null)"; then
  bundled="$(dirname "${gcloud_bin}")/../platform/bundledpython/python.exe"
  [[ -x "${bundled}" ]] && export CLOUDSDK_PYTHON="${bundled}"
fi

# Prompts for a value when the variable is empty; never echoes it.
require_value() {
  local var="$1" label="$2"
  if [[ -z "${!var}" ]]; then
    if [[ ! -t 0 ]]; then
      # No terminal (e.g. run from a tool): 'read -p' would show no prompt and fail silently.
      echo "error: ${label} is not set in ${ENV_FILE} and there is no terminal to prompt for it" >&2
      exit 2
    fi
    read -r -s -p "${label}: " "${var?}" || true
    echo >&2
  fi
  [[ -n "${!var}" ]] || { echo "error: ${label} is empty" >&2; exit 2; }
}

# Creates the secret, or adds a new version when it already exists.
put_secret() {
  local name="$1" value="$2"
  if gcloud secrets describe "${name}" --project "${PROJECT_ID}" >/dev/null 2>&1; then
    printf '%s' "${value}" | gcloud secrets versions add "${name}" --project "${PROJECT_ID}" --data-file=- >/dev/null
    echo "  ${name}: new version added"
  else
    printf '%s' "${value}" | gcloud secrets create "${name}" --project "${PROJECT_ID}" \
      --replication-policy=automatic --data-file=- >/dev/null
    echo "  ${name}: created"
  fi
}

echo "==> Project ${PROJECT_ID} (region ${REGION})"
gcloud config set project "${PROJECT_ID}" >/dev/null
gcloud config set run/region "${REGION}" >/dev/null

echo "==> 1. Enabling APIs (can take a few minutes)"
gcloud services enable --project "${PROJECT_ID}" \
  run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com secretmanager.googleapis.com

echo "==> 2. Storing secrets"
require_value AGENT_API_KEYS "Client API keys (comma-separated)"
put_secret agent-api-keys "${AGENT_API_KEYS}"
for provider in ${PROVIDERS}; do
  case "${provider}" in
    google_genai) require_value GOOGLE_API_KEY "GOOGLE_API_KEY";       put_secret google-api-key "${GOOGLE_API_KEY}" ;;
    openai)       require_value OPENAI_API_KEY "OPENAI_API_KEY";       put_secret openai-api-key "${OPENAI_API_KEY}" ;;
    anthropic)    require_value ANTHROPIC_API_KEY "ANTHROPIC_API_KEY"; put_secret anthropic-api-key "${ANTHROPIC_API_KEY}" ;;
    *) echo "error: unknown provider '${provider}'" >&2; exit 2 ;;
  esac
done

echo "==> 3. IAM for the default compute service account"
PROJECT_NUMBER=$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')
COMPUTE_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
# Runtime: read the mounted secrets. Build: 'gcloud run deploy --source' builds with this account.
for role in roles/secretmanager.secretAccessor roles/run.builder; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${COMPUTE_SA}" --role="${role}" --condition=None >/dev/null
  echo "  ${COMPUTE_SA}: ${role}"
done

echo
echo "Done. Deploy with:"
echo "  PROJECT_ID=${PROJECT_ID} REGION=${REGION} PROVIDERS=\"${PROVIDERS}\" deploy/cloudrun.sh"
