#!/bin/bash
# Startup script of the database VM (DB_MODE=vm), run as root at every boot on
# Container-Optimized OS. It starts Postgres in a container whose data lives on
# the VM's persistent disk, then reports "inventory-db: ready" on the serial
# console, which setup_shared.sh waits for.
#
# The VM has no public address. It reaches Artifact Registry and Secret Manager
# through the subnet's Private Google Access, with its own service account.
set -euo pipefail

metadata() { curl -fsS -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/$1"; }
attribute() { metadata "instance/attributes/$1"; }

image="$(attribute postgres-image)"
db_name="$(attribute db-name)"
db_user="$(attribute db-user)"
data_dir=/mnt/stateful_partition/pgdata   # survives reboots and OS updates

for _ in $(seq 1 30); do docker info >/dev/null 2>&1 && break; sleep 2; done   # Docker may still be starting

if ! docker inspect postgres >/dev/null 2>&1; then
  project="$(metadata project/project-id)"
  token="$(metadata instance/service-accounts/default/token | sed -nE 's/.*"access_token" *: *"([^"]+)".*/\1/p')"
  secret="$(attribute db-password-secret)"
  password="$(curl -fsS -H "Authorization: Bearer $token" \
    "https://secretmanager.googleapis.com/v1/projects/$project/secrets/$secret/versions/latest:access" \
    | sed -nE 's/.*"data" *: *"([^"]+)".*/\1/p' | base64 -d)"
  [ -n "$password" ] || { echo "inventory-db: could not read the password secret"; exit 1; }

  export DOCKER_CONFIG=/var/lib/inventory-docker   # the root file system is read-only on this OS
  mkdir -p "$DOCKER_CONFIG" "$data_dir"
  printf '%s' "$token" | docker login -u oauth2accesstoken --password-stdin "https://${image%%/*}" >/dev/null

  # POSTGRES_PASSWORD only matters on the first start, when the data directory is empty.
  docker run -d --name postgres --restart=always -p 5432:5432 \
    -e POSTGRES_DB="$db_name" -e POSTGRES_USER="$db_user" -e POSTGRES_PASSWORD="$password" \
    -v "$data_dir":/var/lib/postgresql/data "$image" >/dev/null
  unset password token
fi

docker start postgres >/dev/null   # a no-op when Docker has already restarted it
for _ in $(seq 1 90); do
  if docker exec postgres pg_isready -U "$db_user" -d "$db_name" >/dev/null 2>&1; then
    echo "inventory-db: ready"
    exit 0
  fi
  sleep 2
done
echo "inventory-db: Postgres did not become ready within 3 minutes"
exit 1
