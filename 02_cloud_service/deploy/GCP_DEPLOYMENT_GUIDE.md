# Deploying the Inventory Planning Agent on Google Cloud

The deployment follows one path, with Google Cloud services at each step:

```
agent code -> Docker images -> image registry -> serverless containers -> managed Postgres
```

## 1. The big picture

```
Browser (anyone on the internet)
   |  HTTPS
   v
inventory-frontend-vN   Cloud Run, public (ingress all), Gradio on :7860
   |  Direct VPC egress through inventory-subnet (Private Google Access)
   |  + Google identity token of the frontend's service account + X-API-Key
   v
inventory-backend-vN    Cloud Run, ingress INTERNAL, IAM-only, FastAPI + LangChain on :8000
   |                                   |
   v                                   v
Cloud SQL for PostgreSQL 16         Groq API: openai/gpt-oss-120b
inventory-db (shared, persistent,   (Cerebras gpt-oss-120b when Groq fails)
outside every deployment)
```

- **Two images, two jobs.** The frontend has only Gradio and an HTTP client; the backend
  has LangChain and the Postgres driver. Either can be rebuilt and redeployed alone.
- **The backend can't be reached from the internet.** That is a network setting
  (`--ingress=internal`), not a check in the code. Behind it are two more locks: Google
  checks the caller's identity (only the frontend's service account may invoke it), and
  the app checks the `X-API-Key` header.
- **Postgres lives outside the compute.** Cloud Run instances come and go (they scale
  to zero), so all state goes to Cloud SQL. Deleting a version never touches the data.

## 2. Coming from Azure

The same design maps one to one onto Azure, if that is the cloud you know:

| Azure | Google Cloud (here) |
|---|---|
| Subscription | Project, linked to a billing account |
| Resource group per version, e.g. `inventory-rg-$VERSION` | Two Cloud Run services per version, `inventory-backend-$VERSION` and `inventory-frontend-$VERSION`, labelled `version=$VERSION` |
| Azure Container Registry + `az acr build` | Artifact Registry repo `inventory` + Cloud Build (`gcloud builds submit`) |
| Container Apps environment | Cloud Run in one region, plus the private network `inventory-net` |
| Container app, `--ingress internal` | Cloud Run service, `--ingress=internal --no-allow-unauthenticated` |
| Container app, `--ingress external` | Cloud Run service, `--ingress=all --allow-unauthenticated` |
| Container Apps secrets + `secretref:` | Secret Manager + `--set-secrets` |
| Postgres Flexible Server, `Standard_B1ms` | Cloud SQL for PostgreSQL 16, `db-f1-micro` (Enterprise edition) |
| Firewall rule "allow Azure services" (`0.0.0.0`) | No open networks at all: Cloud Run's built-in Cloud SQL connector, allowed by the backend account's `cloudsql.client` role |
| `--min-replicas` / `--max-replicas` | `--min-instances` / `--max-instances` |
| `az containerapp show --query ...fqdn` | `gcloud run services describe --format='value(status.url)'` |
| `az group delete --name $RG` | `VERSION=v1 ./deploy/teardown.sh` |

## 3. Design decisions

| Topic | Options | Choice here |
|---|---|---|
| Database | A new Postgres server per version (every version starts from the seed data, and each deploy waits 5-10 minutes for it), or one shared server that every version reuses | **One shared, persistent instance**, created by `setup_shared.sh` the first time and reused by every later deploy. Data outlives deploys and teardowns |
| Building images | `docker build --platform linux/amd64` + `docker push` on your machine, or a cloud build | **Cloud Build** for deploys (`gcloud builds submit`); `docker compose` for local testing |
| How commands run | Paste commands one at a time, or one versioned script | **One script** (`deployment_steps.sh`, `set -euo pipefail`), parameterised by `$VERSION`. Runs in Git Bash on Windows too |
| Instances | Always one warm instance, or scale to zero | **Max 1 always**: the schema set-up and Gradio's session state assume a single instance. **Min 0 by default** to keep idle cost at zero; `MIN_INSTANCES=1` keeps one warm |
| The frontend's API key | A plain environment variable, or a secret | **Secret Manager** for the frontend too |
| Checking the backend | `curl` from a cloud shell | An internal service can't be reached from Cloud Shell either, so step 8 checks the whole chain **through the frontend** and confirms the backend refuses a direct call. `verify_deployment.py` runs the full checklist |
| Stopping the database between demos | Stop and start the instance | On Google Cloud a stopped instance is still billed for storage and its IP address, so it saves little. The command is in the quick reference anyway |

Also built in:
- the backend refuses to start without an API key, and all its routes need one;
- a separate service account per app, each with only the permissions it needs;
- schema set-up under a Postgres advisory lock, so parallel starts can't race;
- the guardrails, sitting in the backend in front of the agent;
- an audit table and a rate limit on chat requests, since the frontend is public.

## 4. Local run: docker compose

`docker compose up --build` starts `postgres:16-alpine`, the backend and the frontend. The
backend waits for the database's health check and the frontend waits for the backend's.
These are the same Dockerfiles that Cloud Build ships. If port 8000 or 7860 is already
taken on your machine, pick others: `BACKEND_PORT=8010 FRONTEND_PORT=7861 docker compose up --build`.

## 5. One-time setup: `setup_shared.sh`

The shared pieces every version reuses. It creates only what is missing, so
`deployment_steps.sh` simply runs it each time.

| Step | Creates |
|---|---|
| 1 | Checks the gcloud login. Creates the project and links billing if `GCP_BILLING_ACCOUNT_ID` is set |
| 2 | Enables the APIs: Cloud Run, Artifact Registry, Cloud Build, Cloud SQL Admin, Secret Manager, Compute, IAM |
| 3 | Artifact Registry repository `inventory` |
| 4 | Network `inventory-net` and subnet `inventory-subnet` (10.10.0.0/24) with Private Google Access |
| 5 | Service accounts `inventory-backend` (Cloud SQL client) and `inventory-frontend` |
| 6 | Cloud SQL instance `inventory-db` (PostgreSQL 16, `db-f1-micro`, SSL required, deletion protection; **5-10 minutes**), database `inventorydb`, user `inventoryadmin` with a generated password |
| 7 | Secrets: `groq-api-key`, `cerebras-api-key` (if set), `inventory-api-key` (generated once), and `inventory-database-url`. Each is readable only by the app that needs it |

The database password is generated by the script and only ever stored inside the
`inventory-database-url` secret. It is sent to Cloud SQL in a request body, never on a
command line.

## 6. Deploy a version: `deployment_steps.sh`

```bash
VERSION=v1 ./deploy/deployment_steps.sh
```

| Step | What happens |
|---|---|
| 0 | Reads `config.sh` and `.env`; every name is derived from `$VERSION` |
| 1 | Checks the gcloud login |
| 2 | Runs `setup_shared.sh` (creates nothing when everything exists) |
| 3 | Cloud Build builds both images in parallel and pushes them with the tag `$VERSION`. `.gcloudignore` keeps `.env` out of the upload |
| 4 | Deploys the backend: internal ingress, no public access, Cloud SQL connector, secrets, 1 CPU / 1 GiB, max 1 instance |
| 5 | Reads back the backend URL and lets only the frontend's account invoke it |
| 6 | Deploys the frontend: public, with `BACKEND_URL` and all outbound traffic through the private subnet |
| 7 | Prints the public URL |
| 8 | Checks it: the page loads, the frontend's status line shows "Database connected" (frontend -> backend -> Cloud SQL), and the backend refuses a direct call from your machine. A new version's invoker permission takes a minute or so to apply (the backend answers 403 until then), so this step retries for up to 3 minutes |

Older versions keep running. A new version gets new services and new image tags,
and it uses the same database.

## 7. Updates, rollback and teardown

- **New version:** `VERSION=v2 ./deploy/deployment_steps.sh`. v1 keeps running on
  its own URL until you remove it. That is the rollback path: test it before you need it.
- **Redeploy the same version** (a quick fix): run the same command again. Cloud Run
  creates a new revision of the same services.
- **Remove one version:** `VERSION=v1 ./deploy/teardown.sh` deletes its two
  services and images. The database, its data and other versions are untouched.
- **Delete everything:** if the project exists only for this app,
  `gcloud projects delete <your project id>` removes it all. Billing stops, and Google
  keeps the project restorable for 30 days.

## 8. Quick reference

Run these from Git Bash or Cloud Shell. Add `--project <your project id>`
unless that is your default project.

| What | Command |
|---|---|
| List the versions | `gcloud run services list --region us-central1` |
| Backend logs | `gcloud run services logs read inventory-backend-v1 --region us-central1 --limit 50` |
| Frontend logs | `gcloud run services logs read inventory-frontend-v1 --region us-central1 --limit 50` |
| Revisions | `gcloud run revisions list --service inventory-backend-v1 --region us-central1` |
| Keep one instance warm | `gcloud run services update inventory-frontend-v1 --region us-central1 --min-instances 1` |
| Database state | `gcloud sql instances describe inventory-db --format='value(state)'` |
| Connect to the database (Cloud Shell) | `gcloud sql connect inventory-db --user=inventoryadmin --database=inventorydb` (the password is in the `inventory-database-url` secret) |
| Stop / start the database | `gcloud sql instances patch inventory-db --activation-policy=NEVER` / `=ALWAYS` |
| Latest chat audit rows | `SELECT created_at, path, guardrail, tools, latency_ms FROM chat_audit ORDER BY id DESC LIMIT 10;` |

## 9. What happened when it was run (December 2026)

| Stage | Result |
|---|---|
| Local, `docker compose up` | 17/17 checks passed (`verify_deployment.py`). The backend image is 398 MB and the frontend image 668 MB; neither contains the other's libraries |
| One-time setup | About 15 minutes. The Cloud SQL instance took 11 of them |
| Deploy v1 | About 10 minutes: Cloud Build 1 min 50 s, then both services. The first step-8 check met the IAM delay (403), which led to the retry above |
| v1 checks | 15/16. The miss was real: after recording a reorder request, the model's reply didn't say that a manager must approve it |
| v2 | Fix in the output guardrail: when a reorder request was recorded, the answer always states the approval step. `VERSION=v2 ./deploy/deployment_steps.sh` passed with v1 still running: 16/16 checks |
| Shared data | v2 listed the request v1 had created ("Created by version: v1"), the same database across versions |
| Teardown v1 | 2 min 18 s. v1's URL returns 404, v2 and the data are untouched, and only v2's images remain |
| Speed (end to end, over the internet) | SKU lookup about 0.7-1 s; chat answers 1.3-2.1 s (Groq gpt-oss-120b); blocked or off-topic messages under 1 s, with no model call |
| The backend from the internet | HTTP 404 every time |

## 10. Costs

- **Cloud SQL `db-f1-micro` + 10 GB SSD:** about $9.40 a month (about $0.31 a day) while it
  exists. This is the only meaningful cost. A stopped instance still pays for storage and its IP.
  Automated backups are off (the gcloud default), so there is no backup charge.
- **Cloud Run:** with minimum instances 0, both apps scale to zero when idle. Demo traffic
  stays inside the monthly free tier. **Watch open browser tabs:** Gradio keeps a heartbeat
  connection open while a tab shows the page, so the frontend counts as busy the whole time.
  The free tier covers about 50 such hours a month (shared by every project on the billing
  account). After that it costs about $0.09 an hour, roughly $60 for a tab left open for a month.
- **Cloud Build, Artifact Registry, Secret Manager:** a few builds, about 1 GB of images and
  4 secrets. These cost nothing or a few cents a month.
- **Model calls:** Groq's free tier; Cerebras only when Groq fails, at a fraction of a cent
  per answer. The backend caps chat at 20 requests a minute and 500 a day.
- **Set a budget alert** (Billing → Budgets & alerts) before leaving anything running. It
  emails you; it does not stop spending.
