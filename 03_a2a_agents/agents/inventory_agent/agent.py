"""Store Inventory Planning Agent: the entry point that decides whether and how much to reorder.

It consults the Demand Forecasting Agent over A2A, which consults the Pricing Agent
in turn: Inventory -> Demand -> Pricing.

A2A skills:  plan_inventory, check_reorder, get_inventory_status
Plain API:   POST /plan, GET /inventory/status (used by the web page)
Calls:       Demand Forecasting Agent (forecast_demand)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the folder that holds common/

from typing import TypedDict

from fastapi import HTTPException
from langgraph.graph import END, StateGraph
from pydantic import BaseModel

from common.a2a_client import A2AClient
from common.catalog import INVENTORY, PRODUCTS
from common.server import TaskInput, create_agent_app
from common.settings import DEMAND_AGENT_URL, HOST, INVENTORY_AGENT_URL, port_of
from common.types import AgentCard, Artifact, Skill, TaskState

FORECAST_MONTHS = 3

agent_card = AgentCard(
    name="Store Inventory Planning Agent",
    description="Plans reorders by consulting the demand forecasting agent, which consults the pricing agent",
    url=INVENTORY_AGENT_URL,
    skills=[
        Skill(id="plan_inventory", name="Plan Inventory",
              description="Full reorder plan for a product: forecast, price context, decision and quantity"),
        Skill(id="check_reorder", name="Check Reorder Status",
              description="Whether a product's stock is at or below its reorder point (no partner calls)"),
        Skill(id="get_inventory_status", name="Get Inventory Status",
              description="Stock and reorder status of every product"),
    ],
)


def status_rows() -> list[dict]:
    rows = []
    for sku, stock in INVENTORY.items():
        low = stock["current_stock"] <= stock["reorder_point"]
        rows.append({"product_id": sku, "name": PRODUCTS[sku]["name"], "current_stock": stock["current_stock"],
                     "reorder_point": stock["reorder_point"], "needs_reorder": low,
                     "status": "⚠️ LOW" if low else "✓ OK"})
    return rows


# --- LangGraph pipeline for plan_inventory ------------------------------------------

class InventoryState(TypedDict):
    product_id: str
    current_stock: int
    warehouse_capacity: int
    reorder_point: int
    demand_forecast: int | None
    demand_trend: str | None
    recommended_price: float | None
    pricing_strategy: str | None
    demand_fallback: bool
    pricing_fallback: bool
    reorder_needed: bool
    reorder_quantity: int
    action: str
    warnings: list[str]
    analysis: str
    a2a_logs: list[str]


def load_inventory(state: InventoryState) -> dict:
    stock = INVENTORY[state["product_id"]]
    return {"current_stock": stock["current_stock"], "warehouse_capacity": stock["warehouse_capacity"],
            "reorder_point": stock["reorder_point"],
            "a2a_logs": state["a2a_logs"] + [f"Loaded inventory for {state['product_id']}"]}


async def consult_demand_agent(state: InventoryState) -> dict:
    """Ask the Demand Agent for a forecast; it brings back the Pricing Agent's answer too."""
    logs, warnings = list(state["a2a_logs"]), list(state["warnings"])
    try:
        async with A2AClient(DEMAND_AGENT_URL) as demand:
            logs.append("A2A: sending forecast_demand to the Demand Agent")
            task = await demand.send_task("forecast_demand", data={"product_id": state["product_id"],
                                                                   "period_months": FORECAST_MONTHS})
        logs.append(f"A2A: task {task.id[:8]} {task.state.value}")
        if task.state == TaskState.COMPLETED and task.artifacts:
            forecast = task.artifacts[0].data
            logs.append(f"A2A: received forecast {forecast['forecast']} units ({forecast['trend']}), "
                        f"price ${forecast['recommended_price']:.2f} ({forecast['pricing_strategy']})")
            logs += [f"  [Demand Agent] {line}" for line in forecast.get("a2a_logs", [])]
            return {"demand_forecast": forecast["forecast"], "demand_trend": forecast["trend"],
                    "recommended_price": forecast["recommended_price"],
                    "pricing_strategy": forecast["pricing_strategy"],
                    "pricing_fallback": forecast.get("pricing_fallback", False), "demand_fallback": False,
                    "warnings": warnings + forecast.get("warnings", []), "a2a_logs": logs}
        problem = task.error or "no result"
    except Exception as exc:  # noqa: BLE001 - the agent is down or refused the task
        problem = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    logs.append(f"A2A: Demand Agent failed ({problem}); using placeholder estimates")
    warnings.append(f"Demand Agent unavailable ({problem}): the forecast is a placeholder equal to current "
                    f"stock and there is no price, so the order quantity is only a rough estimate.")
    return {"demand_forecast": state["current_stock"], "demand_trend": "stable", "recommended_price": None,
            "pricing_strategy": None, "demand_fallback": True, "warnings": warnings, "a2a_logs": logs}


def calculate_reorder(state: InventoryState) -> dict:
    """Reorder at or below the reorder point; aim for two forecast periods of stock, within capacity."""
    current, capacity = state["current_stock"], state["warehouse_capacity"]
    reorder_needed = current <= state["reorder_point"]
    quantity = 0
    if reorder_needed:
        target = min(state["demand_forecast"] * 2, capacity * 0.8)
        target *= {"increasing": 1.2, "decreasing": 0.8}.get(state["demand_trend"], 1.0)
        quantity = min(max(0, int(target - current)), capacity - current)
    return {"reorder_needed": reorder_needed, "reorder_quantity": quantity}


def determine_action(state: InventoryState) -> dict:
    if not state["reorder_needed"]:
        action = "HOLD - Stock levels adequate"
    elif state["reorder_quantity"] > 0:
        estimate = " (rough estimate, see warnings)" if state["demand_fallback"] else ""
        action = f"REORDER - Order {state['reorder_quantity']} units{estimate}"
    else:
        action = "MONITOR - Near capacity, watch demand"
    return {"action": action}


def generate_report(state: InventoryState) -> dict:
    name = PRODUCTS[state["product_id"]]["name"]
    forecast_note = " (placeholder)" if state["demand_fallback"] else ""
    price_note = " (placeholder)" if state["pricing_fallback"] else ""
    price = "unknown" if state["recommended_price"] is None else f"${state['recommended_price']:.2f}"
    lines = [
        f"📦 INVENTORY PLAN FOR {name.upper()}",
        "",
        "Current Status:",
        f"  • Stock: {state['current_stock']} units",
        f"  • Capacity: {state['warehouse_capacity']} units",
        f"  • Reorder Point: {state['reorder_point']} units",
        "",
        "Intelligence from Partner Agents:",
        f"  • Demand Forecast: {state['demand_forecast']} units ({FORECAST_MONTHS} months){forecast_note}",
        f"  • Demand Trend: {state['demand_trend']}{forecast_note}",
        f"  • Recommended Price: {price}{price_note}",
        f"  • Pricing Strategy: {state['pricing_strategy'] or 'unknown'}{price_note}",
        "",
        "Recommendation:",
        f"  {state['action']}",
    ]
    if state["warnings"]:
        lines += ["", "⚠️ Warnings (a partner agent was unavailable):"] + [f"  • {w}" for w in state["warnings"]]
    lines += ["", "A2A Communication Log:"] + [f"  → {line}" for line in state["a2a_logs"]]
    return {"analysis": "\n".join(lines)}


def build_inventory_graph():
    graph = StateGraph(InventoryState)
    graph.add_node("load_inventory", load_inventory)
    graph.add_node("consult_demand", consult_demand_agent)
    graph.add_node("calculate_reorder", calculate_reorder)
    graph.add_node("determine_action", determine_action)
    graph.add_node("generate_report", generate_report)
    graph.set_entry_point("load_inventory")
    graph.add_edge("load_inventory", "consult_demand")
    graph.add_edge("consult_demand", "calculate_reorder")
    graph.add_edge("calculate_reorder", "determine_action")
    graph.add_edge("determine_action", "generate_report")
    graph.add_edge("generate_report", END)
    return graph.compile()


inventory_graph = build_inventory_graph()


async def run_plan(product_id: str) -> InventoryState:
    return await inventory_graph.ainvoke({
        "product_id": product_id, "current_stock": 0, "warehouse_capacity": 0, "reorder_point": 0,
        "demand_forecast": None, "demand_trend": None, "recommended_price": None, "pricing_strategy": None,
        "demand_fallback": False, "pricing_fallback": False, "reorder_needed": False, "reorder_quantity": 0,
        "action": "", "warnings": [], "analysis": "", "a2a_logs": [],
    })


# --- Skills -----------------------------------------------------------------------

async def plan_inventory_skill(request: TaskInput) -> list[Artifact]:
    result = await run_plan(request.product_id(PRODUCTS))
    return [Artifact(name="inventory_plan", data={key: result[key] for key in (
        "product_id", "current_stock", "reorder_point", "reorder_needed", "reorder_quantity", "action",
        "demand_forecast", "demand_trend", "recommended_price", "pricing_strategy", "warnings", "analysis")})]


async def check_reorder_skill(request: TaskInput) -> list[Artifact]:
    product_id = request.product_id(PRODUCTS)
    stock = INVENTORY[product_id]
    return [Artifact(name="reorder_check", data={
        "product_id": product_id, "current_stock": stock["current_stock"], "reorder_point": stock["reorder_point"],
        "reorder_needed": stock["current_stock"] <= stock["reorder_point"],
        "units_above_reorder_point": stock["current_stock"] - stock["reorder_point"],
    })]


async def get_inventory_status_skill(request: TaskInput) -> list[Artifact]:
    return [Artifact(name="inventory_status", data={"products": status_rows()})]


app = create_agent_app(agent_card, {
    "plan_inventory": plan_inventory_skill,
    "check_reorder": check_reorder_skill,
    "get_inventory_status": get_inventory_status_skill,
})


# --- Plain API for the web page ---------------------------------------------------

class PlanRequest(BaseModel):
    product_id: str


@app.post("/plan")
async def plan(request: PlanRequest):
    if request.product_id not in PRODUCTS:
        raise HTTPException(status_code=404, detail=f"Unknown product '{request.product_id}'.")
    result = await run_plan(request.product_id)
    return {key: result[key] for key in (
        "product_id", "reorder_needed", "reorder_quantity", "action", "warnings", "analysis")}


@app.get("/inventory/status")
async def inventory_status():
    return {"products": status_rows()}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=HOST, port=port_of(INVENTORY_AGENT_URL))
