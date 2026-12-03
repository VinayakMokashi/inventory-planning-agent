"""When a partner agent is down, the plan still comes back, and says clearly what is a placeholder."""


def plan(http, agents, product_id="SKU-002"):
    return http.post(f"{agents.urls['inventory']}/plan", json={"product_id": product_id}).json()


def test_fallbacks_are_flagged(agents, http):
    assert plan(http, agents)["warnings"] == []

    agents.stop("pricing")
    without_pricing = plan(http, agents)
    assert without_pricing["action"] == "REORDER - Order 243 units"   # the quantity doesn't depend on price
    assert len(without_pricing["warnings"]) == 1
    assert without_pricing["warnings"][0].startswith("Pricing Agent unavailable")
    assert "Recommended Price: $49.99 (placeholder)" in without_pricing["analysis"]
    assert "⚠️ Warnings" in without_pricing["analysis"]

    agents.stop("demand")
    without_demand = plan(http, agents)
    assert without_demand["action"] == "REORDER - Order 45 units (rough estimate, see warnings)"
    assert without_demand["warnings"][0].startswith("Demand Agent unavailable")
    assert "Recommended Price: unknown" in without_demand["analysis"]
