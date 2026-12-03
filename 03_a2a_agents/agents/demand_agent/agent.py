"""Demand Forecasting Agent: a forecast from 12 months of sales, adjusted for the price strategy.

To price-adjust a forecast it consults the Pricing Agent over A2A, so it is a
server (to the Inventory Agent) and a client (of the Pricing Agent) at once.

A2A skills:  forecast_demand, analyze_trends
Plain API:   POST /forecast (used by the web page)
Calls:       Pricing Agent (calculate_price)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the folder that holds common/

from typing import TypedDict

from fastapi import HTTPException
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, Field

from common.a2a_client import A2AClient
from common.catalog import PRODUCTS, SALES_HISTORY
from common.server import TaskInput, create_agent_app
from common.settings import DEMAND_AGENT_URL, HOST, PRICING_AGENT_URL, port_of
from common.types import AgentCard, Artifact, Skill, TaskState

# Trend -> (monthly growth factor, confidence)
TREND_FACTORS = {"increasing": (1.08, 0.75), "decreasing": (0.92, 0.70), "stable": (1.00, 0.85)}
# Premium prices sell fewer units, markdowns more
STRATEGY_EFFECT = {"premium": 0.90, "standard": 1.00, "markdown": 1.15}
FALLBACK_PRICE, FALLBACK_STRATEGY = 49.99, "standard"

agent_card = AgentCard(
    name="Demand Forecasting Agent",
    description="Forecasts product demand from sales history and trend, adjusted for the price strategy",
    url=DEMAND_AGENT_URL,
    skills=[
        Skill(id="forecast_demand", name="Forecast Product Demand",
              description="Units expected over the next months (consults the Pricing Agent). "
                          "Data: product_id, optional period_months (1-12, default 3)"),
        Skill(id="analyze_trends", name="Analyze Sales Trends",
              description="Whether a product's monthly sales are rising, falling or stable"),
    ],
)


def trend_of(history: list[int]) -> dict:
    """Compare the average of the second half of the history with the first half."""
    half = len(history) // 2
    first, second = sum(history[:half]) / half, sum(history[half:]) / (len(history) - half)
    if second > first * 1.1:
        trend = "increasing"
    elif second < first * 0.9:
        trend = "decreasing"
    else:
        trend = "stable"
    return {"trend": trend, "first_half_average": round(first, 1), "second_half_average": round(second, 1),
            "change_percent": round((second - first) / first * 100, 1),
            "last_3_months_average": round(sum(history[-3:]) / 3, 1)}


# --- LangGraph pipeline for forecast_demand -----------------------------------------

class DemandState(TypedDict):
    product_id: str
    period_months: int
    history: list[int]
    trend: str
    base_forecast: float          # before the price strategy is known
    forecast: int
    confidence: float
    recommended_price: float | None
    pricing_strategy: str | None
    pricing_fallback: bool
    warnings: list[str]
    analysis: str
    a2a_logs: list[str]


def load_history(state: DemandState) -> dict:
    history = SALES_HISTORY[state["product_id"]]
    return {"history": history,
            "a2a_logs": state["a2a_logs"] + [f"Loaded {len(history)} months of sales for {state['product_id']}"]}


def analyze_trend(state: DemandState) -> dict:
    trend = trend_of(state["history"])["trend"]
    return {"trend": trend, "a2a_logs": state["a2a_logs"] + [f"Trend: {trend}"]}


def base_forecast(state: DemandState) -> dict:
    growth, confidence = TREND_FACTORS[state["trend"]]
    recent = sum(state["history"][-3:]) / 3
    base = recent * state["period_months"] * growth
    return {"base_forecast": base, "confidence": confidence,
            "a2a_logs": state["a2a_logs"] + [f"Base forecast before pricing: {base:.0f} units "
                                             f"over {state['period_months']} months"]}


async def consult_pricing_agent(state: DemandState) -> dict:
    """Ask the Pricing Agent for a price, sending the demand it should price against."""
    logs, warnings = list(state["a2a_logs"]), list(state["warnings"])
    monthly = round(state["base_forecast"] / state["period_months"], 1)
    try:
        async with A2AClient(PRICING_AGENT_URL) as pricing:
            logs.append(f"A2A: sending calculate_price to the Pricing Agent ({monthly:g} units/month)")
            task = await pricing.send_task("calculate_price",
                                           data={"product_id": state["product_id"], "monthly_demand": monthly})
        logs.append(f"A2A: task {task.id[:8]} {task.state.value}")
        if task.state == TaskState.COMPLETED and task.artifacts:
            price = task.artifacts[0].data
            logs.append(f"A2A: received ${price['recommended_price']:.2f}, strategy {price['pricing_strategy']}")
            return {"recommended_price": price["recommended_price"], "pricing_strategy": price["pricing_strategy"],
                    "pricing_fallback": False, "a2a_logs": logs}
        problem = task.error or "no result"
    except Exception as exc:  # noqa: BLE001 - the agent is down or refused the task
        problem = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    logs.append(f"A2A: Pricing Agent failed ({problem}); using a placeholder price")
    warnings.append(f"Pricing Agent unavailable ({problem}): the price ${FALLBACK_PRICE} and the "
                    f"'{FALLBACK_STRATEGY}' strategy are placeholders, so the forecast has no price adjustment.")
    return {"recommended_price": FALLBACK_PRICE, "pricing_strategy": FALLBACK_STRATEGY,
            "pricing_fallback": True, "warnings": warnings, "a2a_logs": logs}


def adjust_for_pricing(state: DemandState) -> dict:
    strategy = state["pricing_strategy"]
    forecast = int(state["base_forecast"] * STRATEGY_EFFECT[strategy])
    note = {"premium": "down 10% for premium pricing",
            "markdown": "up 15% for markdown pricing"}.get(strategy, "no price adjustment")
    return {"forecast": forecast,
            "a2a_logs": state["a2a_logs"] + [f"Forecast {forecast} units ({note})"]}


def generate_analysis(state: DemandState) -> dict:
    name = PRODUCTS[state["product_id"]]["name"]
    placeholder = " (placeholder)" if state["pricing_fallback"] else ""
    return {"analysis": (f"Demand forecast for {name}: {state['forecast']} units over {state['period_months']} months. "
                         f"Trend: {state['trend']}. Confidence: {state['confidence'] * 100:.0f}%. "
                         f"Price context: ${state['recommended_price']:.2f}, "
                         f"{state['pricing_strategy']} strategy{placeholder}.")}


def build_demand_graph():
    graph = StateGraph(DemandState)
    graph.add_node("load_history", load_history)
    graph.add_node("analyze_trend", analyze_trend)
    graph.add_node("base_forecast", base_forecast)
    graph.add_node("consult_pricing", consult_pricing_agent)
    graph.add_node("adjust_for_pricing", adjust_for_pricing)
    graph.add_node("generate_analysis", generate_analysis)
    graph.set_entry_point("load_history")
    graph.add_edge("load_history", "analyze_trend")
    graph.add_edge("analyze_trend", "base_forecast")
    graph.add_edge("base_forecast", "consult_pricing")
    graph.add_edge("consult_pricing", "adjust_for_pricing")
    graph.add_edge("adjust_for_pricing", "generate_analysis")
    graph.add_edge("generate_analysis", END)
    return graph.compile()


demand_graph = build_demand_graph()


async def run_forecast(product_id: str, period_months: int) -> DemandState:
    return await demand_graph.ainvoke({
        "product_id": product_id, "period_months": period_months, "history": [], "trend": "",
        "base_forecast": 0.0, "forecast": 0, "confidence": 0.0, "recommended_price": None,
        "pricing_strategy": None, "pricing_fallback": False, "warnings": [], "analysis": "", "a2a_logs": [],
    })


def forecast_data(result: DemandState) -> dict:
    return {key: result[key] for key in (
        "product_id", "forecast", "trend", "confidence", "period_months", "recommended_price",
        "pricing_strategy", "pricing_fallback", "warnings", "analysis", "a2a_logs")}


# --- Skills -----------------------------------------------------------------------

async def forecast_demand_skill(request: TaskInput) -> list[Artifact]:
    product_id = request.product_id(PRODUCTS)
    period = int(request.number("period_months", default=3, low=1, high=12))
    return [Artifact(name="demand_forecast", data=forecast_data(await run_forecast(product_id, period)))]


async def analyze_trends_skill(request: TaskInput) -> list[Artifact]:
    product_id = request.product_id(PRODUCTS)
    history = SALES_HISTORY[product_id]
    return [Artifact(name="trend_analysis", data={"product_id": product_id, "monthly_sales": history,
                                                  **trend_of(history)})]


app = create_agent_app(agent_card, {
    "forecast_demand": forecast_demand_skill,
    "analyze_trends": analyze_trends_skill,
})


# --- Plain API for the web page ---------------------------------------------------

class ForecastRequest(BaseModel):
    product_id: str
    period_months: int = Field(default=3, ge=1, le=12)


@app.post("/forecast")
async def forecast(request: ForecastRequest):
    if request.product_id not in PRODUCTS:
        raise HTTPException(status_code=404, detail=f"Unknown product '{request.product_id}'.")
    return forecast_data(await run_forecast(request.product_id, request.period_months))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=HOST, port=port_of(DEMAND_AGENT_URL))
