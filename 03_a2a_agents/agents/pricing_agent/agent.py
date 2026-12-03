"""Store Pricing Agent: a price from cost, a target margin, and stock compared with demand.

A2A skills:  calculate_price, analyze_margins, suggest_markdown
Plain API:   POST /price (used by the web page)
Calls:       nobody
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the folder that holds common/

from typing import TypedDict

from fastapi import HTTPException
from langgraph.graph import END, StateGraph
from pydantic import BaseModel

from common.catalog import INVENTORY, PRODUCTS
from common.server import TaskInput, create_agent_app
from common.settings import HOST, PRICING_AGENT_URL, port_of
from common.types import AgentCard, Artifact, Skill

DEFAULT_MONTHLY_DEMAND = 100  # assumed only when a caller sends no demand figure
MARGINS = {"markdown": 0.15, "standard": 0.25, "premium": 0.40}

agent_card = AgentCard(
    name="Store Pricing Agent",
    description="Calculates prices from cost, target margin and how stock compares with demand",
    url=PRICING_AGENT_URL,
    skills=[
        Skill(id="calculate_price", name="Calculate Optimal Price",
              description="Recommended price and pricing strategy for a product. "
                          "Data: product_id, optional monthly_demand (units per month)"),
        Skill(id="analyze_margins", name="Analyze Profit Margins",
              description="Price and profit margin under each strategy (markdown, standard, premium)"),
        Skill(id="suggest_markdown", name="Suggest Markdown",
              description="Markdown price for a product, and whether its stock is high enough to justify one"),
    ],
)


def strategy_for(stock: int, monthly_demand: float) -> str:
    """Plenty of stock for the demand -> markdown; little -> premium; otherwise standard."""
    if stock > monthly_demand * 1.5:
        return "markdown"
    if stock < monthly_demand * 0.5:
        return "premium"
    return "standard"


def price_at(cost: float, margin: float) -> tuple[float, float]:
    """The price for a target margin, rounded to a .99 ending, and the margin (%) it really gives."""
    price = round(cost / (1 - margin)) - 0.01
    return price, (price - cost) / price * 100


# --- LangGraph pipeline for calculate_price ----------------------------------------

class PricingState(TypedDict):
    product_id: str
    monthly_demand: float | None
    cost: float
    current_stock: int
    pricing_strategy: str
    target_margin: float
    recommended_price: float
    margin_percent: float
    analysis: str


def load_product_data(state: PricingState) -> dict:
    product_id = state["product_id"]
    return {"cost": PRODUCTS[product_id]["cost"], "current_stock": INVENTORY[product_id]["current_stock"]}


def determine_strategy(state: PricingState) -> dict:
    demand = state["monthly_demand"] or DEFAULT_MONTHLY_DEMAND
    strategy = strategy_for(state["current_stock"], demand)
    return {"pricing_strategy": strategy, "target_margin": MARGINS[strategy]}


def calculate_price(state: PricingState) -> dict:
    price, margin = price_at(state["cost"], state["target_margin"])
    return {"recommended_price": price, "margin_percent": margin}


def generate_analysis(state: PricingState) -> dict:
    name = PRODUCTS[state["product_id"]]["name"]
    if state["monthly_demand"]:
        basis = f"{state['current_stock']} in stock vs {state['monthly_demand']:g}/month demand"
    else:
        basis = (f"{state['current_stock']} in stock vs an assumed {DEFAULT_MONTHLY_DEMAND}/month "
                 f"(no demand figure was sent)")
    return {"analysis": (f"Pricing for {name}: recommended ${state['recommended_price']:.2f} "
                         f"(cost ${state['cost']:.2f}, margin {state['margin_percent']:.1f}%). "
                         f"Strategy: {state['pricing_strategy']} ({basis}).")}


def build_pricing_graph():
    graph = StateGraph(PricingState)
    graph.add_node("load_data", load_product_data)
    graph.add_node("determine_strategy", determine_strategy)
    graph.add_node("calculate_price", calculate_price)
    graph.add_node("generate_analysis", generate_analysis)
    graph.set_entry_point("load_data")
    graph.add_edge("load_data", "determine_strategy")
    graph.add_edge("determine_strategy", "calculate_price")
    graph.add_edge("calculate_price", "generate_analysis")
    graph.add_edge("generate_analysis", END)
    return graph.compile()


pricing_graph = build_pricing_graph()


def run_pricing(product_id: str, monthly_demand: float | None) -> PricingState:
    return pricing_graph.invoke({
        "product_id": product_id, "monthly_demand": monthly_demand, "cost": 0.0, "current_stock": 0,
        "pricing_strategy": "", "target_margin": 0.0, "recommended_price": 0.0, "margin_percent": 0.0,
        "analysis": "",
    })


# --- Skills -----------------------------------------------------------------------

async def calculate_price_skill(request: TaskInput) -> list[Artifact]:
    product_id = request.product_id(PRODUCTS)
    result = run_pricing(product_id, request.number("monthly_demand", low=0.01))
    return [Artifact(name="pricing_recommendation", data={
        "product_id": product_id,
        "recommended_price": result["recommended_price"],
        "cost": result["cost"],
        "margin_percent": result["margin_percent"],
        "pricing_strategy": result["pricing_strategy"],
        "monthly_demand_used": result["monthly_demand"] or DEFAULT_MONTHLY_DEMAND,
        "analysis": result["analysis"],
    })]


async def analyze_margins_skill(request: TaskInput) -> list[Artifact]:
    product_id = request.product_id(PRODUCTS)
    cost = PRODUCTS[product_id]["cost"]
    strategies = {}
    for strategy, margin in MARGINS.items():
        price, actual = price_at(cost, margin)
        strategies[strategy] = {"price": price, "margin_percent": round(actual, 1),
                                "profit_per_unit": round(price - cost, 2)}
    recommended = run_pricing(product_id, request.number("monthly_demand", low=0.01))["pricing_strategy"]
    return [Artifact(name="margin_analysis", data={
        "product_id": product_id, "cost": cost, "strategies": strategies, "recommended_strategy": recommended,
    })]


async def suggest_markdown_skill(request: TaskInput) -> list[Artifact]:
    product_id = request.product_id(PRODUCTS)
    cost = PRODUCTS[product_id]["cost"]
    stock = INVENTORY[product_id]["current_stock"]
    demand = request.number("monthly_demand", low=0.01) or DEFAULT_MONTHLY_DEMAND
    standard_price, _ = price_at(cost, MARGINS["standard"])
    markdown_price, markdown_margin = price_at(cost, MARGINS["markdown"])
    justified = strategy_for(stock, demand) == "markdown"
    reason = (f"{stock} in stock is more than 1.5x the {demand:g}/month demand" if justified
              else f"{stock} in stock is not more than 1.5x the {demand:g}/month demand")
    return [Artifact(name="markdown_suggestion", data={
        "product_id": product_id,
        "markdown_recommended": justified,
        "reason": reason,
        "markdown_price": markdown_price,
        "standard_price": standard_price,
        "discount_percent": round((standard_price - markdown_price) / standard_price * 100, 1),
        "markdown_margin_percent": round(markdown_margin, 1),
    })]


app = create_agent_app(agent_card, {
    "calculate_price": calculate_price_skill,
    "analyze_margins": analyze_margins_skill,
    "suggest_markdown": suggest_markdown_skill,
})


# --- Plain API for the web page ---------------------------------------------------

class PriceRequest(BaseModel):
    product_id: str
    monthly_demand: float | None = None


@app.post("/price")
async def get_price(request: PriceRequest):
    if request.product_id not in PRODUCTS:
        raise HTTPException(status_code=404, detail=f"Unknown product '{request.product_id}'.")
    result = run_pricing(request.product_id, request.monthly_demand)
    return {
        "product_id": request.product_id,
        "recommended_price": result["recommended_price"],
        "margin_percent": result["margin_percent"],
        "pricing_strategy": result["pricing_strategy"],
        "analysis": result["analysis"],
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=HOST, port=port_of(PRICING_AGENT_URL))
