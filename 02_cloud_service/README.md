# Inventory Planning Agent on Google Cloud

A retail inventory assistant split the way production apps are: a public
**Gradio frontend**, an internal-only **FastAPI + LangChain backend**, and a
persistent **PostgreSQL** database. It runs locally with `docker compose` and
deploys to Google Cloud with one versioned script, with Postgres on managed Cloud SQL
or on a free-tier VM.

```
Browser (anyone on the internet)
   |  HTTPS
   v
inventory-frontend-vN   Cloud Run, public, Gradio on :7860
   |  private network (Direct VPC egress) + Google identity token + X-API-Key
   v
inventory-backend-vN    Cloud Run, INTERNAL ONLY, FastAPI + LangChain agent on :8000
   |                                   |
   v                                   v
PostgreSQL 16: Cloud SQL, or an     Groq: openai/gpt-oss-120b
e2-micro VM with a private address (Cerebras gpt-oss-120b as fallback)
(shared by every version, outlives every deployment)
```

## What it does

- **SKU lookup (fast path):** type `SKU001` and get stock, demand, lead time and the
  reorder decision straight from the database. No model call; well under a second.
- **Chat (slow path):** "Should I reorder SKU001?", "Calculate the optimal order for
  SKU004", "What is running low?", follow-ups such as "What about shampoo?", and
  "Create a reorder request for SKU002" (recorded for a manager to approve).
- **The store's rule decides, not the model:** reorder when stock is at or below
  lead time x average daily demand; order one lead time of demand. The tools
  compute it in code, and an output check corrects any answer that contradicts it.
- **Guardrails in the backend:** regex rules, personal-data masking, Meta's Llama
  Prompt Guard 2 classifier, a topic filter, an output check, a rate limit, and an
  audit row in Postgres for every chat request.

## Run it locally

Needs Docker. Put your keys in `.env` (copy `.env.example`; only `GROQ_API_KEY` is required), then:

```bash
docker compose up --build
```

Open http://127.0.0.1:7860. The backend's API docs are at http://127.0.0.1:8000/docs
(locally only; send the header `X-API-Key: local-dev-key`). If those ports are taken:
`BACKEND_PORT=8010 FRONTEND_PORT=7861 docker compose up --build`.

## Deploy to Google Cloud

Needs the gcloud CLI (`gcloud auth login`) and bash (on Windows, Git Bash).
Fill the Google Cloud part of `.env`, including `DB_MODE` (`cloudsql`, the default, or `vm`
for the free-tier database VM), then:

```bash
VERSION=v1 ./deploy/deployment_steps.sh   # one-time setup runs inside it
python deploy/verify_deployment.py <frontend URL> --backend <backend URL>
VERSION=v1 ./deploy/teardown.sh           # remove one version; data stays
```

The step-by-step explanation, the design decisions, the Azure equivalents and the costs
are in [deploy/GCP_DEPLOYMENT_GUIDE.md](deploy/GCP_DEPLOYMENT_GUIDE.md).

**Costs:** with `DB_MODE=vm` the whole app fits Google Cloud's free tier at demo traffic
(about $0 a month); with `DB_MODE=cloudsql` the managed database adds about $9.40 a month. An open browser tab keeps the frontend
busy (Gradio's heartbeat), so close tabs you aren't using, and set a budget alert.

## Tests and results

```bash
pip install pytest httpx
pytest tests                                   # 42 offline tests: reorder rule, SKU parsing, guardrails
python deploy/verify_deployment.py http://127.0.0.1:7860 --backend http://127.0.0.1:8000
```

`verify_deployment.py` drives the running app through the frontend's own API, the same
calls a browser makes. Results (December 2026):

- **Local (`docker compose`):** 17/17 checks.
- **Google Cloud:** 16/16 checks. The backend answered 404 to every direct call from the
  internet.
- **Versions side by side:** two versions ran at once on one database (the second listed a
  reorder request the first had created), and removing one left the other and the data
  untouched.
- **Speed, end to end:** SKU lookup about 1 s, chat answers 1.3-2.1 s, blocked or off-topic
  messages under 1 s with no model call. Prompt Guard caught a reworded attack that the
  pattern rules let through (attack score 0.999).

## Files

```
backend/            FastAPI app (api.py), agent + pipeline (agent.py), guardrails.py,
                    reorder rule (inventory.py), Postgres access (db.py), init_db.py,
                    model gateway (llm.py), prompts.py, Dockerfile
frontend/           Gradio app (app.py), Dockerfile
db/schema.sql       tables + sample catalog (19 SKUs), safe to run on every start
docker-compose.yml  local Postgres + backend + frontend
deploy/             config.sh (every name), setup_shared.sh (one-time pieces),
                    deployment_steps.sh (deploy one version), teardown.sh,
                    cloudbuild.yaml, verify_deployment.py, GCP_DEPLOYMENT_GUIDE.md,
                    db_vm_startup.sh + copy_image.yaml (the database VM),
                    cleanup_policy.json (deletes untagged image builds)
tests/              offline tests of the rule and the guardrails (pytest)
```
