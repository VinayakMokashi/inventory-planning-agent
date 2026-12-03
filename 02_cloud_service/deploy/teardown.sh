#!/usr/bin/env bash
# Remove ONE version: its two Cloud Run services and its two images.
# The database and its data, the registry, network, accounts and secrets stay,
# so every other version keeps working.
#
#   VERSION=v1 ./deploy/teardown.sh
set -euo pipefail
source "$(dirname "$0")/config.sh"

step "Removing version $VERSION from $PROJECT_ID"
for service in "$FRONTEND_SERVICE" "$BACKEND_SERVICE"; do
  if exists gcloud run services describe "$service" --region="$REGION"; then
    gcloud run services delete "$service" --region="$REGION"
  else
    info "$service: not found (already removed?)"
  fi
done
# Each version is its own Cloud Build, so no other version shares these images.
for image in "$FRONTEND_IMAGE" "$BACKEND_IMAGE"; do
  if exists gcloud artifacts docker images describe "$image"; then
    gcloud artifacts docker images delete "$image" --delete-tags
  else
    info "${image##*/}: not found"
  fi
done

step "Versions still running"
gcloud run services list --region="$REGION" --filter="metadata.labels.app=inventory-planner" \
  --format="table(metadata.name, metadata.labels.version, status.url)"
info "Cloud SQL instance $DB_INSTANCE and its data were not touched."
