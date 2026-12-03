# Retail agents that talk over A2A

Three small agents plan a store's inventory together. Each runs as its own web service,
describes itself with an **agent card**, and hands work to the others as **tasks** in the
style of the A2A (Agent-to-Agent) protocol.

```
Your question -> Inventory Agent --A2A--> Demand Agent --A2A--> Pricing Agent
                 (:8003, entry point)     (:8001)               (:8002)
                       ^                       |                      |
                       |                       +<-- price, strategy --+
                       +---- forecast + price -+
```

Ask "Should we reorder Running Shoes?" and the Inventory Agent asks the Demand Agent for a
forecast. The Demand Agent first asks the Pricing Agent for a price, then adjusts its
forecast for the pricing strategy. The answer flows back up the chain.

Every agent here is plain Python rules, run as a LangGraph pipeline: no model calls, so it
is fast, free and repeatable. The protocol doesn't care what is inside an agent. Any of
them could be swapped for an LLM agent, or for another team's service, without the others
changing, as long as it keeps its card and skills.

## Run it

```bash
pip install -r requirements.txt
python run_agents.py          # starts the three agents and the web page; Ctrl+C stops them all
```

Open http://127.0.0.1:7860 and try "Should we reorder Running Shoes?", "Show inventory status",
"Forecast demand for Coffee Maker" or "Get pricing for Yoga Mat". The panel on the right reads
each agent's card and lists the skills it advertises.

To start the services one by one, run `python agents/demand_agent/agent.py`,
`python agents/pricing_agent/agent.py`, `python agents/inventory_agent/agent.py` and
`python frontend/app.py`, each in its own terminal. The ports come from `common/settings.py`
and can be changed with `DEMAND_AGENT_URL`, `PRICING_AGENT_URL`, `INVENTORY_AGENT_URL` and
`FRONTEND_PORT`.

## The protocol

| Piece | Here |
|---|---|
| **Agent card** (discovery) | `GET /.well-known/agent.json`: name, description, URL and skills. A client reads it before sending a task and refuses a skill the card doesn't list |
| **Skill** | A named capability on the card, such as `calculate_price` |
| **Task** | `POST /tasks/send` with a skill id and a message. Its state moves submitted -> working -> completed or failed, and `history` records the path |
| **Message** | A list of parts: free text (`"price the yoga mat"`) and/or structured data (`{"product_id": "SKU-004"}`) |
| **Artifact** | The task's result, as named JSON |
| **Task lookup** | `GET /tasks/{id}` returns a stored task (the last 1,000 per agent, in memory) |

```bash
curl http://127.0.0.1:8002/.well-known/agent.json
curl -X POST http://127.0.0.1:8002/tasks/send -H "Content-Type: application/json" \
  -d '{"skill_id": "calculate_price", "message": {"parts": [{"type": "text", "text": "price the yoga mat"}]}}'
```

## The agents

| Agent | Skills | What it does | Calls |
|---|---|---|---|
| Inventory Planning (:8003) | `plan_inventory`, `check_reorder`, `get_inventory_status` | Reorders when stock is at or below the reorder point. Target stock: two forecast periods, capped at 80% of warehouse capacity, then +20% on a rising trend (-20% falling); the order never overfills the warehouse | Demand |
| Demand Forecasting (:8001) | `forecast_demand`, `analyze_trends` | Trend from the last 12 months (second half vs first). Forecast = last 3 months' average x months x trend growth, then x0.9 for premium prices or x1.15 for markdowns | Pricing |
| Store Pricing (:8002) | `calculate_price`, `analyze_margins`, `suggest_markdown` | Strategy from stock vs monthly demand: over 1.5x -> markdown (15% margin), under 0.5x -> premium (40%), otherwise standard (25%). Price = cost / (1 - margin), rounded to .99 | Nobody |

The web page uses each agent's plain API (`/plan`, `/forecast`, `/price`, `/inventory/status`);
the agents talk to each other over A2A.

**Example, running shoes (SKU-002):** 45 in stock, reorder point 50. Sales are rising, so
the forecast before pricing is 427 units over 3 months (142 a month). With 45 in stock
against 142 a month, Pricing picks a premium price of $107.99. Premium prices sell fewer
units, so the forecast drops to 383. Inventory orders 243 units (2 x 383 capped at 240,
+20% for the rising trend, minus the 45 in stock).

## When a partner is down

The chain still answers, and says so. With the Pricing Agent stopped, the plan shows
"Recommended Price: $49.99 (placeholder)" and a warning. With the Demand Agent stopped
too, it orders 45 units "(rough estimate, see warnings)", because the forecast is only a
placeholder equal to current stock.

## Tests

```bash
pytest tests
```

37 tests, about 25 seconds. Unit tests cover product lookup, pricing maths, trends and
input checks. The end-to-end tests start the three agents on spare ports (18001-18003)
and check the cards, every skill, the full chain, unknown skills, task lookup by id,
text messages and both fallbacks.

## How this differs from the official A2A protocol

This is a compact version of A2A's ideas, not an implementation of the specification:

- **Wire format:** the official protocol sends JSON-RPC 2.0 messages to one endpoint and
  has its own field names. Here, plain REST routes carry simpler JSON, and the caller names
  the skill.
- **No streaming or push notifications:** every task finishes within its request.
- **No authentication:** the agents listen on 127.0.0.1 only. A real deployment would
  declare an authentication scheme on its cards and check it.
- **In-memory tasks:** restarting an agent forgets its tasks.

## What changed from the original demo

This folder started from Abhijith's multi-agent demo (see [NOTICE](../NOTICE)). Changes:

- **Skills do what the card says.** Each skill has its own handler; before, every task ran
  the same pipeline whatever skill was asked. An unknown skill now fails the task instead
  of answering.
- **Tasks are stored**, so `GET /tasks/{id}` works and shows the state history.
- **No silent guessing:** product names are understood in text messages ("the yoga mat").
  A message that names no product, or an unknown one, fails with a clear error instead of
  being answered for SKU-001.
- **Fallbacks are flagged:** placeholders are marked in the plan and listed as warnings,
  not only in the log.
- **Pricing sees the forecast:** the Demand Agent sends its pre-pricing forecast (per
  month) to the Pricing Agent. Before, Pricing was called first and always assumed 100
  units of demand.
- **Discovery is used:** clients read the partner's card and check the skill before
  sending a task, and the web page lists each agent's skills from its card.
- **Portable and local:** one launcher for every OS (`run_agents.py`), configurable ports,
  services bound to 127.0.0.1, `127.0.0.1` instead of `localhost` (IPv6 delays on
  Windows), and one shared TLS context (loading the CA bundle took over a second per call
  on Windows).
- Tests added; unused dependencies removed.

## Files

```
common/
  types.py        protocol types: agent card, skill, task, message, artifact
  server.py       shared server routes, task store and input parsing
  a2a_client.py   discovery + sending tasks
  catalog.py      the sample store data and product lookup from text
  settings.py     URLs and ports
agents/
  inventory_agent/agent.py, demand_agent/agent.py, pricing_agent/agent.py
frontend/app.py   the Gradio web page
run_agents.py     starts everything; Ctrl+C stops everything
tests/            unit, end-to-end and fallback tests
```
