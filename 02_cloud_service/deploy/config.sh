# Every name the deployment scripts use, in one place. Sourced by setup_shared.sh,
# deployment_steps.sh and teardown.sh; not meant to be run on its own.
#
# "Establish your system variables separately and first."
#
# Each setting comes from the environment first, then the .env file next to
# docker-compose.yml (or the file named by ENV_FILE), then the default below.

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$APP_DIR/.env}"

# Read one KEY=value line from the env file without running the file as shell
# code: `source .env` breaks (or runs words as commands) when a value has spaces.
env_value() {
  local line
  [ -f "$ENV_FILE" ] || return 0
  line="$(grep -E "^[[:space:]]*(export[[:space:]]+)?$1=" "$ENV_FILE" | tail -n 1 || true)"
  line="${line#*=}"
  line="${line%$'\r'}"
  if [[ "$line" =~ ^\"(.*)\"$ ]] || [[ "$line" =~ ^\'(.*)\'$ ]]; then
    line="${BASH_REMATCH[1]}"
  else
    line="${line%%[[:space:]]#*}"              # drop an inline " # comment"
    line="${line%"${line##*[![:space:]]}"}"    # and trailing spaces
  fi
  printf '%s' "$line"
}

setting() {  # setting NAME [DEFAULT]
  local value="${!1:-}"
  [ -n "$value" ] || value="$(env_value "$1")"
  printf '%s' "${value:-${2:-}}"
}

# --- Where --------------------------------------------------------------------
PROJECT_ID="$(setting GCP_PROJECT_ID)"
REGION="$(setting GCP_REGION us-central1)"
BILLING_ACCOUNT_ID="$(setting GCP_BILLING_ACCOUNT_ID)"  # only used to create the project

# --- Shared: created once by setup_shared.sh, reused by every version ----------
AR_REPO=inventory                # Artifact Registry repository for the images
DB_NAME=inventorydb
DB_USER=inventoryadmin

# Where Postgres runs (DB_MODE in .env):
#   cloudsql  Cloud SQL for PostgreSQL: managed patching and maintenance, about $9.40/month
#   vm        Postgres in a container on an e2-micro VM with no public address, inside
#             Google Cloud's free tier (one e2-micro in us-west1, us-central1 or us-east1)
DB_MODE="$(setting DB_MODE cloudsql)"
DB_INSTANCE=inventory-db         # cloudsql: the Cloud SQL instance
DB_TIER=db-f1-micro              # cloudsql: smallest shared-core machine
DB_VM=inventory-db-vm            # vm: the database VM
DB_VM_ZONE="$(setting DB_VM_ZONE "$REGION-a")"
DB_VM_IP="$(setting DB_VM_IP 10.10.0.50)"  # vm: reserved private address that DATABASE_URL points to
DB_VM_SA_NAME=inventory-db-vm    # vm: the VM's own identity (pulls the image, reads its password)
DB_VM_ADDRESS=inventory-db-ip
DB_VM_FIREWALL=inventory-allow-postgres
NETWORK=inventory-net            # private path from the public frontend to the internal backend
SUBNET=inventory-subnet
SUBNET_RANGE=10.10.0.0/24
BACKEND_SA_NAME=inventory-backend
FRONTEND_SA_NAME=inventory-frontend
SECRET_API_KEY=inventory-api-key       # X-API-Key shared by frontend and backend
SECRET_GROQ=groq-api-key
SECRET_CEREBRAS=cerebras-api-key       # optional fallback model provider
SECRET_DB_URL=inventory-database-url   # holds the generated database password
SECRET_DB_PASSWORD=inventory-db-password  # vm: the password the database VM starts Postgres with

# --- Per version: VERSION=v2 ./deploy/deployment_steps.sh -------------
VERSION="$(setting VERSION v1)"
BACKEND_SERVICE="inventory-backend-$VERSION"
FRONTEND_SERVICE="inventory-frontend-$VERSION"
REGISTRY="$REGION-docker.pkg.dev/$PROJECT_ID/$AR_REPO"
BACKEND_IMAGE="$REGISTRY/inventory-backend:$VERSION"
FRONTEND_IMAGE="$REGISTRY/inventory-frontend:$VERSION"
POSTGRES_IMAGE="$REGISTRY/postgres:16-alpine"   # vm: copied from Docker Hub once
# 0 = scale to zero when idle (costs nothing idle, first request waits for a cold start)
# 1 = one instance always warm (the written guide's choice; billed around the clock)
MIN_INSTANCES="$(setting MIN_INSTANCES 0)"
LABELS="app=inventory-planner,version=$VERSION"

BACKEND_SA="$BACKEND_SA_NAME@$PROJECT_ID.iam.gserviceaccount.com"
FRONTEND_SA="$FRONTEND_SA_NAME@$PROJECT_ID.iam.gserviceaccount.com"
DB_CONNECTION_NAME="$PROJECT_ID:$REGION:$DB_INSTANCE"
DB_VM_SA="$DB_VM_SA_NAME@$PROJECT_ID.iam.gserviceaccount.com"

# Point every gcloud command at this project and region without changing your
# gcloud defaults, and never stop to ask questions.
export CLOUDSDK_CORE_PROJECT="$PROJECT_ID"
export CLOUDSDK_RUN_REGION="$REGION"
export CLOUDSDK_CORE_DISABLE_PROMPTS=1
# Git Bash on Windows rewrites arguments that start with "/" into Windows paths
# (gcloud's own launcher relies on that), so the scripts never pass an argument
# that starts with "/": files are given as relative paths from APP_DIR.

step() { printf '\n=== %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
exists() { "$@" >/dev/null 2>&1; }  # true when a describe command finds the resource

retry() {  # retry ATTEMPTS DELAY command...: new service accounts take a moment to appear
  local attempts="$1" delay="$2" i
  shift 2
  for ((i = 1; i <= attempts; i++)); do
    "$@" && return 0
    ((i < attempts)) && sleep "$delay"
  done
  return 1
}

[ -n "$PROJECT_ID" ] || die "GCP_PROJECT_ID is not set. Put it in $ENV_FILE (see .env.example)."
[[ "$VERSION" =~ ^[a-z0-9]([a-z0-9-]{0,18}[a-z0-9])?$ ]] \
  || die "VERSION must be lowercase letters, digits or hyphens (for example v1), not '$VERSION'."
[[ "$DB_MODE" == cloudsql || "$DB_MODE" == vm ]] || die "DB_MODE must be cloudsql or vm, not '$DB_MODE'."

cd "$APP_DIR"
