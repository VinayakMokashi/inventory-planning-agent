"""End-to-end tests: the three agents run as real processes and call each other over A2A."""

import pytest


def send(http, url, skill_id, data=None, text=None):
    parts = []
    if text:
        parts.append({"type": "text", "text": text})
    if data:
        parts.append({"type": "data", "data": data})
    response = http.post(f"{url}/tasks/send", json={"skill_id": skill_id, "message": {"role": "user", "parts": parts}})
    response.raise_for_status()
    return response.json()["task"]


def test_cards_advertise_skills(agents, http):
    expected = {
        "demand": {"forecast_demand", "analyze_trends"},
        "pricing": {"calculate_price", "analyze_margins", "suggest_markdown"},
        "inventory": {"plan_inventory", "check_reorder", "get_inventory_status"},
    }
    for name, skills in expected.items():
        card = http.get(f"{agents.urls[name]}/.well-known/agent.json").json()
        assert {skill["id"] for skill in card["skills"]} == skills
        assert card["url"] == agents.urls[name]


def test_full_chain_plans_a_reorder(agents, http):
    plan = http.post(f"{agents.urls['inventory']}/plan", json={"product_id": "SKU-002"}).json()
    assert plan["action"] == "REORDER - Order 243 units"
    assert plan["warnings"] == []
    report = plan["analysis"]
    assert "Demand Forecast: 383 units" in report and "Recommended Price: $107.99" in report
    assert "[Demand Agent] A2A: received $107.99, strategy premium" in report


def test_pricing_sees_the_demand_forecast(agents, http):
    # Demand sends its pre-pricing forecast as monthly demand (297 units / 3 months = 99).
    task = send(http, agents.urls["demand"], "forecast_demand", data={"product_id": "SKU-003"})
    forecast = task["artifacts"][0]["data"]
    assert "A2A: sending calculate_price to the Pricing Agent (99 units/month)" in forecast["a2a_logs"]
    assert (forecast["pricing_strategy"], forecast["forecast"]) == ("markdown", 341)


@pytest.mark.parametrize("agent, skill, data, artifact", [
    ("pricing", "calculate_price", {"product_id": "SKU-001"}, "pricing_recommendation"),
    ("pricing", "analyze_margins", {"product_id": "SKU-001"}, "margin_analysis"),
    ("pricing", "suggest_markdown", {"product_id": "SKU-003", "monthly_demand": 99}, "markdown_suggestion"),
    ("demand", "forecast_demand", {"product_id": "SKU-001"}, "demand_forecast"),
    ("demand", "analyze_trends", {"product_id": "SKU-001"}, "trend_analysis"),
    ("inventory", "plan_inventory", {"product_id": "SKU-004"}, "inventory_plan"),
    ("inventory", "check_reorder", {"product_id": "SKU-004"}, "reorder_check"),
    ("inventory", "get_inventory_status", None, "inventory_status"),
])
def test_every_skill_does_its_own_job(agents, http, agent, skill, data, artifact):
    task = send(http, agents.urls[agent], skill, data=data)
    assert task["state"] == "completed", task["error"]
    assert task["history"] == ["submitted", "working", "completed"]
    assert task["artifacts"][0]["name"] == artifact


def test_skill_results(agents, http):
    margins = send(http, agents.urls["pricing"], "analyze_margins", data={"product_id": "SKU-001"})
    assert margins["artifacts"][0]["data"]["strategies"]["standard"]["price"] == 59.99
    markdown = send(http, agents.urls["pricing"], "suggest_markdown", data={"product_id": "SKU-003", "monthly_demand": 99})
    assert markdown["artifacts"][0]["data"]["markdown_recommended"] is True
    check = send(http, agents.urls["inventory"], "check_reorder", data={"product_id": "SKU-001"})
    assert check["artifacts"][0]["data"]["reorder_needed"] is False


def test_unknown_skill_fails_instead_of_answering(agents, http):
    task = send(http, agents.urls["pricing"], "no_such_skill", data={"product_id": "SKU-003"})
    assert task["state"] == "failed"
    assert "Unknown skill 'no_such_skill'" in task["error"] and "suggest_markdown" in task["error"]


def test_tasks_can_be_fetched_by_id(agents, http):
    task = send(http, agents.urls["pricing"], "calculate_price", data={"product_id": "SKU-005"})
    stored = http.get(f"{agents.urls['pricing']}/tasks/{task['id']}").json()
    assert stored["state"] == "completed" and stored["artifacts"] == task["artifacts"]
    assert http.get(f"{agents.urls['pricing']}/tasks/not-a-task").status_code == 404


def test_text_messages_understand_product_names(agents, http):
    task = send(http, agents.urls["pricing"], "calculate_price", text="price the yoga mat please")
    assert task["artifacts"][0]["data"]["product_id"] == "SKU-004"
    task = send(http, agents.urls["pricing"], "calculate_price", text="price the unicorn")
    assert task["state"] == "failed" and "No product found" in task["error"]
