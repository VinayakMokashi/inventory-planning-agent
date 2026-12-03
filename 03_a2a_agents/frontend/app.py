"""Gradio web page for the three agents.

A question is routed by keywords: planning questions go to the Inventory Agent (which
starts the A2A chain), forecasts to the Demand Agent, prices to the Pricing Agent.
The page uses each agent's plain API; the agents talk to each other over A2A.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the folder that holds common/

import asyncio
import ssl

import gradio as gr
import httpx

from common.catalog import PRODUCTS, find_product_id
from common.settings import DEMAND_AGENT_URL, FRONTEND_PORT, HOST, INVENTORY_AGENT_URL, PRICING_AGENT_URL

# Built once and shared. By default every new httpx client loads its own CA bundle,
# which takes over a second on some Windows machines.
SSL_CONTEXT = ssl.create_default_context()

AGENTS = [("Demand Agent", DEMAND_AGENT_URL), ("Pricing Agent", PRICING_AGENT_URL),
          ("Inventory Agent", INVENTORY_AGENT_URL)]

STATUS_WORDS = ["status", "all products", "overview", "list", "show all"]
INVENTORY_WORDS = ["inventory", "plan", "reorder", "stock", "restock", "should we order", "need to order",
                   "running low"]
DEMAND_WORDS = ["demand", "forecast", "predict", "sales", "trend"]
PRICING_WORDS = ["price", "pricing", "cost", "margin", "markdown"]

EXAMPLES = ["Create inventory plan for SKU-001", "Should we reorder Running Shoes?", "Show inventory status",
            "Forecast demand for Coffee Maker", "Get pricing for Yoga Mat", "Plan inventory for SKU-004"]


def detect_intent(query: str) -> str:
    """Which agent should answer: status, inventory, demand or pricing (inventory by default)."""
    query = query.lower()
    asks_status = any(word in query for word in STATUS_WORDS)
    # "Show inventory status" contains "inventory" too, and a plan needs a product.
    if asks_status and find_product_id(query) is None:
        return "status"
    if any(word in query for word in INVENTORY_WORDS):
        return "inventory"
    if asks_status:
        return "status"
    if any(word in query for word in DEMAND_WORDS):
        return "demand"
    if any(word in query for word in PRICING_WORDS):
        return "pricing"
    return "inventory"


def client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, verify=SSL_CONTEXT)


async def agent_status(name: str, url: str) -> str:
    """Discovery in action: read the agent's card and list the skills it advertises."""
    try:
        async with client(2.0) as http:
            response = await http.get(f"{url}/.well-known/agent.json")
        response.raise_for_status()
        card = response.json()
        skills = ", ".join(skill["id"] for skill in card["skills"])
        return f"✅ {name}: {card['name']}\n     skills: {skills}"
    except Exception:  # noqa: BLE001
        return f"❌ {name}: not running ({url})"


async def get_agent_statuses() -> str:
    return "\n".join(await asyncio.gather(*(agent_status(name, url) for name, url in AGENTS)))


def warnings_block(warnings: list[str]) -> str:
    return "" if not warnings else "\n\n⚠️ Warnings:\n" + "\n".join(f"  • {w}" for w in warnings)


async def call_demand_forecast(product_id: str, months: int = 3) -> str:
    try:
        async with client(30.0) as http:
            response = await http.post(f"{DEMAND_AGENT_URL}/forecast",
                                       json={"product_id": product_id, "period_months": months})
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        return f"Error connecting to the Demand Agent: {exc}"
    placeholder = " (placeholder)" if data["pricing_fallback"] else ""
    output = (f"📊 DEMAND FORECAST\n\nProduct: {PRODUCTS[product_id]['name']}\nPeriod: {months} months\n\n"
              f"Forecast: {data['forecast']} units\nTrend: {data['trend'].upper()}\n"
              f"Confidence: {data['confidence'] * 100:.0f}%\n"
              f"Price Context: ${data['recommended_price']:.2f} ({data['pricing_strategy']} strategy){placeholder}\n\n"
              f"{data['analysis']}{warnings_block(data['warnings'])}\n\nA2A Communication Log:")
    return output + "".join(f"\n  → {line}" for line in data["a2a_logs"])


async def call_pricing_agent(product_id: str) -> str:
    try:
        async with client(10.0) as http:
            response = await http.post(f"{PRICING_AGENT_URL}/price", json={"product_id": product_id})
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        return f"Error connecting to the Pricing Agent: {exc}"
    return (f"💰 PRICING RECOMMENDATION\n\nProduct: {PRODUCTS[product_id]['name']}\n\n"
            f"Recommended Price: ${data['recommended_price']:.2f}\nProfit Margin: {data['margin_percent']:.1f}%\n"
            f"Strategy: {data['pricing_strategy'].upper()}\n\n{data['analysis']}")


async def call_inventory_plan(product_id: str) -> str:
    try:
        async with client(60.0) as http:
            response = await http.post(f"{INVENTORY_AGENT_URL}/plan", json={"product_id": product_id})
        response.raise_for_status()
        return response.json()["analysis"]
    except Exception as exc:  # noqa: BLE001
        return f"Error connecting to the Inventory Agent: {exc}"


async def get_inventory_status() -> str:
    try:
        async with client(10.0) as http:
            response = await http.get(f"{INVENTORY_AGENT_URL}/inventory/status")
        response.raise_for_status()
        products = response.json()["products"]
    except Exception as exc:  # noqa: BLE001
        return f"Error connecting to the Inventory Agent: {exc}"
    lines = ["📋 INVENTORY STATUS", ""]
    lines += [f"{p['status']} {p['name']} ({p['product_id']}): {p['current_stock']} units "
              f"(reorder point {p['reorder_point']})" for p in products]
    return "\n".join(lines)


async def process_query(query: str) -> str:
    if not query.strip():
        return "Please enter a question. Try: 'Create inventory plan for SKU-001'"
    intent = detect_intent(query)
    if intent == "status":
        return await get_inventory_status()
    product_id = find_product_id(query)
    if product_id is None or product_id not in PRODUCTS:
        names = ", ".join(f"{sku} {p['name']}" for sku, p in PRODUCTS.items())
        unknown = f"'{product_id}' is not one of our products." if product_id else \
            "I couldn't identify a product in your question."
        return f"🤔 {unknown}\n\nName one of: {names}.\nExample: \"Create inventory plan for SKU-001\""
    if intent == "demand":
        return await call_demand_forecast(product_id)
    if intent == "pricing":
        return await call_pricing_agent(product_id)
    return await call_inventory_plan(product_id)


def handle_query(query: str) -> str:
    return asyncio.run(process_query(query))


def refresh_status() -> str:
    return asyncio.run(get_agent_statuses())


def fill_with(text: str):
    """A click handler that puts an example question in the box."""
    return lambda: text


with gr.Blocks(title="A2A Retail Multi-Agent Demo") as demo:
    gr.Markdown("# 🏪 Retail multi-agent system over A2A\nAsk in plain English; the question goes to the "
                "right agent, and the agents call each other over A2A.")
    with gr.Row():
        with gr.Column(scale=3):
            query_input = gr.Textbox(label="Ask a question", placeholder="e.g., Create inventory plan for SKU-001",
                                     lines=2)
            with gr.Row():
                submit_btn = gr.Button("🚀 Submit", variant="primary")
                clear_btn = gr.Button("🗑️ Clear")
        with gr.Column(scale=2):
            gr.Markdown("### Agents (from their cards)")
            status_output = gr.Textbox(show_label=False, lines=6, interactive=False)
            refresh_btn = gr.Button("🔄 Refresh", size="sm")

    response_output = gr.Textbox(label="Response", lines=25, interactive=False)

    gr.Markdown("### 💡 Try these questions")
    with gr.Row():
        example_buttons = [gr.Button(text, size="sm") for text in EXAMPLES[:3]]
    with gr.Row():
        example_buttons += [gr.Button(text, size="sm") for text in EXAMPLES[3:]]

    gr.Markdown("""
### How it works

```
Your question -> Inventory Agent --A2A--> Demand Agent --A2A--> Pricing Agent
                                                                      |
                  <-- inventory plan <-- forecast + price <-----------+
```

| SKU | Product |
|-----|---------|
| SKU-001 | Wireless Headphones |
| SKU-002 | Running Shoes |
| SKU-003 | Coffee Maker |
| SKU-004 | Yoga Mat |
| SKU-005 | Backpack |
""")

    submit_btn.click(fn=handle_query, inputs=[query_input], outputs=[response_output])
    query_input.submit(fn=handle_query, inputs=[query_input], outputs=[response_output])
    clear_btn.click(fn=lambda: ("", ""), outputs=[query_input, response_output])
    refresh_btn.click(fn=refresh_status, outputs=status_output)
    demo.load(fn=refresh_status, outputs=status_output)
    for button, text in zip(example_buttons, EXAMPLES):
        button.click(fn=fill_with(text), outputs=query_input)


if __name__ == "__main__":
    demo.launch(server_name=HOST, server_port=FRONTEND_PORT, theme=gr.themes.Soft())
