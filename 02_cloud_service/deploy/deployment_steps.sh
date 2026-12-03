#!/usr/bin/env bash
# Deploy one version of the Inventory Planning Agent to Google Cloud Run.
# One command, nine steps:
#
#   VERSION=v1 ./deploy/deployment_steps.sh
#
# Every VERSION gets its own pair of Cloud Run services and its own image tags,
# so older versions keep running untouched (that is the rollback path). All
# versions share one persistent database: Cloud SQL, or the database VM when
# DB_MODE=vm.
set -euo pipefail
source "$(dirname "$0")/config.sh"

step "Step 0: configuration (from config.sh and .env)"
info "project $PROJECT_ID, region $REGION, version $VERSION"
info "backend  service $BACKEND_SERVICE, image $BACKEND_IMAGE"
info "frontend service $FRONTEND_SERVICE, image $FRONTEND_IMAGE"

step "Step 1: login"
gcloud auth print-access-token >/dev/null 2>&1 || die "Not logged in (or the session expired). Run: gcloud auth login"
info "ok"

step "Step 2: shared pieces (registry, network, accounts, database, secrets): create only what's missing"
./deploy/setup_shared.sh

step "Step 3: build both images in Cloud Build and push them to Artifact Registry"
# Your machine never runs Docker for this: the source is uploaded (minus what
# .gcloudignore lists, such as .env) and built in the cloud.
gcloud builds submit . --config=deploy/cloudbuild.yaml \
  --substitutions="_BACKEND_IMAGE=$BACKEND_IMAGE,_FRONTEND_IMAGE=$FRONTEND_IMAGE"

step "Step 4: deploy the backend: internal only, no public access, secrets from Secret Manager"
secrets="GROQ_API_KEY=$SECRET_GROQ:latest,API_KEY=$SECRET_API_KEY:latest,DATABASE_URL=$SECRET_DB_URL:latest"
if exists gcloud secrets describe "$SECRET_CEREBRAS"; then
  secrets="$secrets,CEREBRAS_API_KEY=$SECRET_CEREBRAS:latest"
fi
if [ "$DB_MODE" = cloudsql ]; then
  db_flags=(--add-cloudsql-instances="$DB_CONNECTION_NAME")
else
  # The database VM has only a private address: reach it through the private network.
  db_flags=(--network="$NETWORK" --subnet="$SUBNET" --vpc-egress=private-ranges-only)
  if exists gcloud run services describe "$BACKEND_SERVICE" --region="$REGION"; then
    db_flags+=(--clear-cloudsql-instances)  # when an existing version moves off Cloud SQL
  fi
fi
# --ingress=internal: requests from the internet never reach it.
# --no-allow-unauthenticated: callers also need a Google identity allowed to invoke it.
# --max-instances=1: one copy, so the schema setup at start-up never runs twice at once.
gcloud run deploy "$BACKEND_SERVICE" --image="$BACKEND_IMAGE" --region="$REGION" \
  --service-account="$BACKEND_SA" --port=8000 \
  --ingress=internal --no-allow-unauthenticated \
  "${db_flags[@]}" \
  --set-secrets="$secrets" --set-env-vars="APP_VERSION=$VERSION" \
  --cpu=1 --memory=1Gi --min-instances="$MIN_INSTANCES" --max-instances=1 \
  --cpu-boost --labels="$LABELS"

step "Step 5: read back the backend's URL and let only the frontend's account call it"
BACKEND_URL="$(gcloud run services describe "$BACKEND_SERVICE" --region="$REGION" --format='value(status.url)')"
retry 6 10 gcloud run services add-iam-policy-binding "$BACKEND_SERVICE" --region="$REGION" \
  --member="serviceAccount:$FRONTEND_SA" --role=roles/run.invoker >/dev/null
info "Backend URL: $BACKEND_URL"
info "(internal only: it answers the frontend, not your browser)"

step "Step 6: deploy the frontend: public, its calls to the backend go through the private network"
# --vpc-egress=all-traffic + the subnet's Private Google Access is what makes the
# frontend's requests count as internal for the backend.
# --max-instances=1 + --session-affinity: Gradio keeps session state in memory.
gcloud run deploy "$FRONTEND_SERVICE" --image="$FRONTEND_IMAGE" --region="$REGION" \
  --service-account="$FRONTEND_SA" --port=7860 \
  --ingress=all --allow-unauthenticated \
  --network="$NETWORK" --subnet="$SUBNET" --vpc-egress=all-traffic \
  --set-env-vars="BACKEND_URL=$BACKEND_URL,APP_VERSION=$VERSION" \
  --set-secrets="API_KEY=$SECRET_API_KEY:latest" \
  --cpu=1 --memory=1Gi --min-instances="$MIN_INSTANCES" --max-instances=1 \
  --session-affinity --cpu-boost --labels="$LABELS"

step "Step 7: the public URL"
FRONTEND_URL="$(gcloud run services describe "$FRONTEND_SERVICE" --region="$REGION" --format='value(status.url)')"
info "Frontend URL: $FRONTEND_URL"

step "Step 8: check it"
page="$(curl -s -o /dev/null -w '%{http_code}' --max-time 120 "$FRONTEND_URL/")"
info "frontend page: HTTP $page (expect 200; the first request may wait for a cold start)"
# Ask the frontend for its status line: that request travels frontend -> private
# network -> backend -> database, so "Database ... connected" proves the whole chain.
# A brand-new invoker permission can take a few minutes to apply (the backend
# answers 403 until then), so keep asking for up to 3 minutes.
chain=""
for attempt in 1 2 3 4 5 6 7 8 9 10 11 12; do
  event="$(curl -s --max-time 60 -X POST "$FRONTEND_URL/gradio_api/call/status" \
    -H 'Content-Type: application/json' -d '{"data": []}' | sed -n 's/.*"event_id" *: *"\([^"]*\)".*/\1/p')"
  chain="$(curl -s --max-time 120 "$FRONTEND_URL/gradio_api/call/status/$event" | sed -n 's/^data: //p' | tail -n 1)"
  [[ "$chain" == *connected* ]] && break
  info "not yet ($attempt/12): ${chain:-no answer}. New permissions take a few minutes to apply; retrying in 15 s"
  sleep 15
done
info "status through the frontend: $chain"
direct="$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 "$BACKEND_URL/health")"
info "backend called directly from this machine: HTTP $direct (expect 404 or 403: not reachable)"
[ "$page" = 200 ] || die "The frontend did not answer with 200."
[[ "$chain" == *connected* ]] || die "The frontend could not reach the backend and database."
[[ "$direct" == 403 || "$direct" == 404 ]] || die "The backend answered a direct request (HTTP $direct); it should be internal only."

step "Done: version $VERSION is live"
info "Open $FRONTEND_URL"
info "SKU lookup (try SKU001) answers in well under a second; a chat answer takes a few seconds."
info "Remove this version later with: VERSION=$VERSION ./deploy/teardown.sh"
