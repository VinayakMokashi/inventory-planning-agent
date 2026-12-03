"""Offline tests of the plain-code parts: product lookup, pricing maths, trends and task input."""

import pytest

from agents.demand_agent.agent import trend_of
from agents.pricing_agent.agent import MARGINS, price_at, strategy_for
from common.catalog import PRODUCTS, SALES_HISTORY, find_product_id
from common.server import TaskError, TaskInput, create_agent_app
from common.types import AgentCard, Message, MessagePart, Skill


@pytest.mark.parametrize("text, expected", [
    ("Create inventory plan for SKU-001", "SKU-001"),
    ("plan sku 4 please", "SKU-004"),
    ("sku004", "SKU-004"),
    ("price the yoga mat please", "SKU-004"),
    ("Should we reorder Running Shoes?", "SKU-002"),
    ("How are sneakers selling?", "SKU-002"),
    ("Forecast demand for Coffee Maker", "SKU-003"),
    ("backpacks", "SKU-005"),
    ("SKU-999", "SKU-999"),          # a code is returned even if unknown, so callers can say so
    ("Should I reorder unicorn food?", None),
    ("", None),
])
def test_find_product_id(text, expected):
    assert find_product_id(text) == expected


@pytest.mark.parametrize("stock, demand, strategy", [
    (200, 99, "markdown"),    # more than 1.5x a month of demand
    (45, 142.2, "premium"),   # less than half a month
    (150, 198, "standard"),
])
def test_strategy_for(stock, demand, strategy):
    assert strategy_for(stock, demand) == strategy


def test_price_at_rounds_to_99_and_reports_the_real_margin():
    price, margin = price_at(PRODUCTS["SKU-001"]["cost"], MARGINS["standard"])
    assert price == 59.99
    assert round(margin, 1) == 25.0
    assert price_at(PRODUCTS["SKU-004"]["cost"], MARGINS["premium"])[0] == 24.99


def test_trend_of():
    trend = trend_of(SALES_HISTORY["SKU-002"])
    assert trend["trend"] == "increasing"
    assert trend["first_half_average"] == 91.7 and trend["second_half_average"] == 122.5
    assert trend_of([100] * 12)["trend"] == "stable"
    assert trend_of(list(range(200, 80, -10)))["trend"] == "decreasing"


def message(text=None, data=None):
    parts = []
    if text:
        parts.append(MessagePart(type="text", text=text))
    if data:
        parts.append(MessagePart(type="data", data=data))
    return Message(parts=parts)


def test_task_input_reads_data_and_text():
    request = TaskInput.from_message(message(text="what about the yoga mat", data={"period_months": 6}))
    assert request.product_id(PRODUCTS) == "SKU-004"
    assert request.number("period_months", default=3, low=1, high=12) == 6


@pytest.mark.parametrize("msg, error", [
    (message(text="price the unicorn"), "No product found"),
    (message(data={"product_id": "SKU-999"}), "Unknown product 'SKU-999'"),
])
def test_task_input_refuses_to_guess(msg, error):
    with pytest.raises(TaskError, match=error):
        TaskInput.from_message(msg).product_id(PRODUCTS)


def test_task_input_checks_numbers():
    with pytest.raises(TaskError, match="between 1 and 12"):
        TaskInput.from_message(message(data={"period_months": 40})).number("period_months", low=1, high=12)
    with pytest.raises(TaskError, match="must be a number"):
        TaskInput.from_message(message(data={"monthly_demand": "lots"})).number("monthly_demand")


def test_card_and_handlers_must_match():
    card = AgentCard(name="x", description="x", url="http://x", skills=[Skill(id="a", name="a", description="a")])

    async def handler(request):
        return []

    with pytest.raises(ValueError, match="differ"):
        create_agent_app(card, {"a": handler, "b": handler})
