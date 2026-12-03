#!/usr/bin/env bash
# One-time setup of the shared, persistent pieces that every version reuses:
#
#   ./deploy/setup_shared.sh
#
#   1. login check, project (created if GCP_BILLING_ACCOUNT_ID is set) and billing
#   2. the Google Cloud APIs the app needs
#   3. Artifact Registry repository for the images
#   4. private network for frontend -> backend traffic
#   5. one service account per app, each with only what it needs
#   6. the database, depending on DB_MODE:
#        cloudsql  Cloud SQL for PostgreSQL 16 + database + user
#        vm        Postgres 16 in a container on a free-tier e2-micro VM, private address only
#   7. secrets in Secret Manager, readable only by the app that needs them
#
# Safe to run again: it creates only what is missing, and stores a new secret
# version only when a key in .env changed. deployment_steps.sh runs it every time.
set -euo pipefail
source "$(dirname "$0")/config.sh"

random_alnum() { head -c 1024 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9' | cut -c "1-$1"; }

put_secret() {  # put_secret NAME VALUE: the value goes through stdin, never the command line
  local name="$1" value="$2"
  if ! exists gcloud secrets describe "$name"; then
    gcloud secrets create "$name" --replication-policy=automatic --labels=app=inventory-planner >/dev/null
  elif [ "$(gcloud secrets versions access latest --secret="$name" 2>/dev/null)" = "$value" ]; then
    info "secret $name: unchanged"
    return 0
  fi
  printf '%s' "$value" | gcloud secrets versions add "$name" --data-file=- >/dev/null
  info "secret $name: new version stored"
}

grant_secret() {  # grant_secret SECRET SERVICE_ACCOUNT_EMAIL
  retry 6 10 gcloud secrets add-iam-policy-binding "$1" --member="serviceAccount:$2" \
    --role=roles/secretmanager.secretAccessor >/dev/null
}

db_user_exists() {  # grep reads all of gcloud's output (grep -q could stop early and break the pipe)
  gcloud sql users list --instance="$DB_INSTANCE" --format='value(name)' | grep -x "$DB_USER" >/dev/null
}

set_db_password() {  # create the database user or reset its password, through the REST API
  local password="$1" method url body response code operation
  # gcloud's --password flag would put the password on the command line and in
  # gcloud's log files; the REST API takes it in the request body instead.
  if db_user_exists; then
    method=PUT
    url="https://sqladmin.googleapis.com/v1/projects/$PROJECT_ID/instances/$DB_INSTANCE/users?name=$DB_USER"
  else
    method=POST
    url="https://sqladmin.googleapis.com/v1/projects/$PROJECT_ID/instances/$DB_INSTANCE/users"
  fi
  body="$(printf '{"name": "%s", "password": "%s"}' "$DB_USER" "$password")"
  response="$(printf '%s' "$body" | curl -sS -X "$method" "$url" -w '\n%{http_code}' \
    -H "Authorization: Bearer $(gcloud auth print-access-token)" \
    -H "Content-Type: application/json" --data-binary @-)"
  code="${response##*$'\n'}"
  [ "$code" = 200 ] || die "Cloud SQL user request failed (HTTP $code): ${response%$'\n'*}"
  operation="$(printf '%s' "$response" | sed -n '/"name":/{s/.*"name": *"\([^"]*\)".*/\1/p;q;}')"
  [ -z "$operation" ] || gcloud sql operations wait "$operation" --timeout=300 >/dev/null
}

setup_cloud_sql() {
  if ! exists gcloud sql instances describe "$DB_INSTANCE"; then
    info "creating it. This is the slow step: 5-10 minutes."
    gcloud sql instances create "$DB_INSTANCE" --database-version=POSTGRES_16 --edition=enterprise \
      --tier="$DB_TIER" --region="$REGION" --availability-type=zonal \
      --storage-type=SSD --storage-size=10 --ssl-mode=ENCRYPTED_ONLY --deletion-protection
  fi
  local state current_url db_password
  state="$(gcloud sql instances describe "$DB_INSTANCE" --format='value(state)')"
  [ "$state" = RUNNABLE ] || die "Cloud SQL instance $DB_INSTANCE is $state, not RUNNABLE."
  exists gcloud sql databases describe "$DB_NAME" --instance="$DB_INSTANCE" \
    || gcloud sql databases create "$DB_NAME" --instance="$DB_INSTANCE" >/dev/null
  # The password is generated here and kept only inside the database-URL secret.
  # Alphanumeric, so the URL needs no escaping. A new one is also set when the
  # secret points at another database (for example after switching DB_MODE).
  current_url="$(gcloud secrets versions access latest --secret="$SECRET_DB_URL" 2>/dev/null || true)"
  if [[ "$current_url" != *"/cloudsql/$DB_CONNECTION_NAME"* ]] || ! db_user_exists; then
    db_password="$(random_alnum 32)"
    set_db_password "$db_password"
    put_secret "$SECRET_DB_URL" \
      "postgresql://$DB_USER:$db_password@/$DB_NAME?host=/cloudsql/$DB_CONNECTION_NAME"
  fi
  info "$DB_CONNECTION_NAME, database $DB_NAME, user $DB_USER"
}

setup_database_vm() {
  case "$REGION" in
    us-west1|us-central1|us-east1) ;;
    *) info "note: the free e2-micro is only offered in us-west1, us-central1 and us-east1; in $REGION it is billed" ;;
  esac
  # The password is generated once and kept only in Secret Manager; the VM reads it at boot.
  exists gcloud secrets describe "$SECRET_DB_PASSWORD" || put_secret "$SECRET_DB_PASSWORD" "$(random_alnum 32)"
  grant_secret "$SECRET_DB_PASSWORD" "$DB_VM_SA"

  if ! exists gcloud artifacts docker images describe "$POSTGRES_IMAGE"; then
    info "copying postgres:16-alpine into Artifact Registry (about a minute)"
    gcloud builds submit --no-source --config=deploy/copy_image.yaml \
      --substitutions="_TARGET=$POSTGRES_IMAGE" >/dev/null
  fi

  exists gcloud compute addresses describe "$DB_VM_ADDRESS" --region="$REGION" \
    || gcloud compute addresses create "$DB_VM_ADDRESS" --region="$REGION" --subnet="$SUBNET" \
         --addresses="$DB_VM_IP" >/dev/null
  # Only machines in the private subnet (the backend's Cloud Run instances) may connect.
  exists gcloud compute firewall-rules describe "$DB_VM_FIREWALL" \
    || gcloud compute firewall-rules create "$DB_VM_FIREWALL" --network="$NETWORK" --direction=INGRESS \
         --action=allow --rules=tcp:5432 --source-ranges="$SUBNET_RANGE" --target-tags=inventory-db >/dev/null

  if ! exists gcloud compute instances describe "$DB_VM" --zone="$DB_VM_ZONE"; then
    info "creating $DB_VM (e2-micro, no public address)"
    gcloud compute instances create "$DB_VM" --zone="$DB_VM_ZONE" --machine-type=e2-micro \
      --network-interface="network=$NETWORK,subnet=$SUBNET,private-network-ip=$DB_VM_IP,no-address" \
      --image-family=cos-stable --image-project=cos-cloud \
      --boot-disk-size=10GB --boot-disk-type=pd-standard \
      --service-account="$DB_VM_SA" --scopes=cloud-platform \
      --tags=inventory-db --labels=app=inventory-planner \
      --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring --deletion-protection \
      --metadata="postgres-image=$POSTGRES_IMAGE,db-password-secret=$SECRET_DB_PASSWORD,db-name=$DB_NAME,db-user=$DB_USER,google-logging-enabled=true" \
      --metadata-from-file=startup-script=deploy/db_vm_startup.sh >/dev/null
  fi
  # The startup script prints a ready line on the serial console; wait up to 5 minutes for it.
  local ready="" db_password
  for _ in $(seq 1 30); do
    if gcloud compute instances get-serial-port-output "$DB_VM" --zone="$DB_VM_ZONE" 2>/dev/null \
         | grep -F "inventory-db: ready" >/dev/null; then
      ready=yes
      break
    fi
    sleep 10
  done
  [ -n "$ready" ] || die "Postgres on $DB_VM did not report ready. Look at:
    gcloud compute instances get-serial-port-output $DB_VM --zone=$DB_VM_ZONE"

  # The backend reaches the VM at its reserved private address.
  db_password="$(gcloud secrets versions access latest --secret="$SECRET_DB_PASSWORD")"
  put_secret "$SECRET_DB_URL" "postgresql://$DB_USER:$db_password@$DB_VM_IP:5432/$DB_NAME"
  info "$DB_VM at $DB_VM_IP:5432 ($DB_VM_ZONE), database $DB_NAME, user $DB_USER"
}

step "1/7 Login, project and billing"
gcloud auth print-access-token >/dev/null 2>&1 || die "Not logged in (or the session expired). Run: gcloud auth login"
if ! exists gcloud projects describe "$PROJECT_ID"; then
  [ -n "$BILLING_ACCOUNT_ID" ] \
    || die "Project $PROJECT_ID does not exist. Create it, or set GCP_BILLING_ACCOUNT_ID so this script can."
  info "creating project $PROJECT_ID"
  gcloud projects create "$PROJECT_ID" --name="Inventory Planner" >/dev/null
fi
if [ "$(gcloud billing projects describe "$PROJECT_ID" --format='value(billingEnabled)')" != True ]; then
  [ -n "$BILLING_ACCOUNT_ID" ] \
    || die "Billing is off for $PROJECT_ID. Link a billing account, or set GCP_BILLING_ACCOUNT_ID."
  info "linking billing account"
  gcloud billing projects link "$PROJECT_ID" --billing-account="$BILLING_ACCOUNT_ID" >/dev/null
fi
info "project $PROJECT_ID, billing on"

step "2/7 APIs (the first run takes a minute or two)"
gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  sqladmin.googleapis.com secretmanager.googleapis.com compute.googleapis.com iam.googleapis.com
info "enabled"

step "3/7 Artifact Registry repository '$AR_REPO' (shared by all versions)"
if ! exists gcloud artifacts repositories describe "$AR_REPO" --location="$REGION"; then
  gcloud artifacts repositories create "$AR_REPO" --repository-format=docker --location="$REGION" \
    --description="Inventory planner images" --labels=app=inventory-planner
fi
# Redeploying a version leaves its previous build untagged; delete those after a day so
# the registry stays inside the free 0.5 GB of storage.
gcloud artifacts repositories set-cleanup-policies "$AR_REPO" --location="$REGION" \n  --policy=deploy/cleanup_policy.json --no-dry-run >/dev/null
info "$REGISTRY (untagged builds are deleted after a day)"

step "4/7 Private network '$NETWORK' (the frontend reaches the internal backend through it)"
exists gcloud compute networks describe "$NETWORK" \
  || gcloud compute networks create "$NETWORK" --subnet-mode=custom >/dev/null
if ! exists gcloud compute networks subnets describe "$SUBNET" --region="$REGION"; then
  gcloud compute networks subnets create "$SUBNET" --network="$NETWORK" --region="$REGION" \
    --range="$SUBNET_RANGE" --enable-private-ip-google-access >/dev/null
elif [ "$(gcloud compute networks subnets describe "$SUBNET" --region="$REGION" \
          --format='value(privateIpGoogleAccess)')" != True ]; then
  gcloud compute networks subnets update "$SUBNET" --region="$REGION" --enable-private-ip-google-access
fi
info "$SUBNET $SUBNET_RANGE in $REGION, Private Google Access on"

step "5/7 Service accounts (one identity per app)"
accounts=("$BACKEND_SA_NAME" "$FRONTEND_SA_NAME")
if [ "$DB_MODE" = vm ]; then
  accounts+=("$DB_VM_SA_NAME")
fi
for name in "${accounts[@]}"; do
  exists gcloud iam service-accounts describe "$name@$PROJECT_ID.iam.gserviceaccount.com" \
    || gcloud iam service-accounts create "$name" --display-name="Inventory planner $name" >/dev/null
done
if [ "$DB_MODE" = cloudsql ]; then
  # Only the backend talks to the database (through Cloud Run's built-in Cloud SQL connector).
  retry 6 10 gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$BACKEND_SA" \
    --role=roles/cloudsql.client --condition=None >/dev/null
  info "$BACKEND_SA (Cloud SQL client)"
else
  # The database VM pulls its image and writes its logs with its own identity.
  retry 6 10 gcloud artifacts repositories add-iam-policy-binding "$AR_REPO" --location="$REGION" \
    --member="serviceAccount:$DB_VM_SA" --role=roles/artifactregistry.reader >/dev/null
  retry 6 10 gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$DB_VM_SA" \
    --role=roles/logging.logWriter --condition=None >/dev/null
  info "$BACKEND_SA (reaches the database VM over the private network)"
  info "$DB_VM_SA (pulls the Postgres image, reads its password, writes logs)"
fi
info "$FRONTEND_SA (may call the backend; granted per version at deploy time)"

if [ "$DB_MODE" = cloudsql ]; then
  step "6/7 Cloud SQL for PostgreSQL '$DB_INSTANCE' (persistent, outside every deployment)"
  setup_cloud_sql
else
  step "6/7 Postgres on the database VM '$DB_VM' (persistent, outside every deployment)"
  setup_database_vm
fi

step "7/7 Secrets (Secret Manager)"
groq_key="$(setting GROQ_API_KEY)"
[ -n "$groq_key" ] || die "GROQ_API_KEY is not set in $ENV_FILE."
put_secret "$SECRET_GROQ" "$groq_key"
cerebras_key="$(setting CEREBRAS_API_KEY)"
if [ -n "$cerebras_key" ]; then
  put_secret "$SECRET_CEREBRAS" "$cerebras_key"
fi
api_key="$(setting API_KEY)"
if [ -n "$api_key" ]; then
  put_secret "$SECRET_API_KEY" "$api_key"
elif ! exists gcloud secrets describe "$SECRET_API_KEY"; then
  put_secret "$SECRET_API_KEY" "$(random_alnum 40)"  # picked once, reused by every version
fi
unset groq_key cerebras_key api_key
for secret in "$SECRET_GROQ" "$SECRET_API_KEY" "$SECRET_DB_URL"; do
  grant_secret "$secret" "$BACKEND_SA"
done
if exists gcloud secrets describe "$SECRET_CEREBRAS"; then
  grant_secret "$SECRET_CEREBRAS" "$BACKEND_SA"
fi
grant_secret "$SECRET_API_KEY" "$FRONTEND_SA"
info "backend reads: groq key, cerebras key (if set), API key, database URL"
info "frontend reads: API key only"

step "Shared setup complete"
