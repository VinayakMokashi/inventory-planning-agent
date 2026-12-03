"""The agent and the full request pipeline:

    input guardrails -> query rewriting (follow-ups) -> LangChain agent with
    database tools -> output guardrail -> audit row in Postgres

The tools do the arithmetic and the writing in plain code (inventory.py, db.py);
the model only decides which tool to call and how to word the answer.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, ModelFallbackMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

import db
import guardrails
import llm
from inventory import Product, find_skus, normalize_sku
from prompts import BLOCKED, MODEL_UNAVAILABLE, REWRITE_PROMPT, SYSTEM_PROMPT

APP_VERSION = os.getenv("APP_VERSION", "local")


# --- Tools ------------------------------------------------------------------------
def _resolve(sku_id: str) -> Product | str:
    sku = normalize_sku(sku_id)
    product = db.get_product(sku) if sku else None
    if product:
        return product
    hints = [] if sku else db.search_products(sku_id)
    hint = f" Did you mean: {', '.join(f'{p.sku_id} ({p.name})' for p in hints)}?" if hints else ""
    return f"SKU NOT FOUND: '{sku_id}' is not in the catalog.{hint} find_products looks up SKU ids by name."


@tool
def lookup_sku(sku_id: str) -> str:
    """Current stock, average daily demand and lead time for one SKU id such as SKU001."""
    product = _resolve(sku_id)
    if isinstance(product, str):
        return product
    return f"{product.sku_id} {product.name} ({product.category}): {product.facts()}."


@tool
def find_products(name: str) -> str:
    """Find SKU ids by product name or category, for example 'toothpaste' or 'fresh food'."""
    hits = db.search_products(name)
    if not hits:
        return f"NO PRODUCT FOUND for '{name}'. list_inventory shows every SKU."
    return "\n".join(f"{p.sku_id}: {p.name} ({p.category})" for p in hits)


@tool
def check_reorder(sku_id: str) -> str:
    """Apply the store's reorder rule to one SKU: whether to reorder now and how many units to order."""
    product = _resolve(sku_id)
    return product if isinstance(product, str) else product.decision()


@tool
def list_inventory(only_low: bool = False) -> str:
    """Every SKU with stock, days of stock left and status. only_low=true lists only SKUs that need a reorder."""
    products = [p for p in db.list_products() if p.reorder_needed or not only_low]
    if not products:
        return "No SKU needs a reorder right now."
    lines = []
    for p in products:
        days = "no demand" if p.days_of_stock is None else f"{p.days_of_stock:.1f} days left"
        status = f"REORDER {p.order_quantity} units" if p.reorder_needed else "OK"
        lines.append(f"{p.sku_id} {p.name}: {p.current_stock} units, {days}, "
                     f"lead time {p.lead_time_days} days -> {status}")
    return ("SKUs that need a reorder:\n" if only_low else "All SKUs:\n") + "\n".join(lines)


@tool
def create_reorder_request(sku_id: str) -> str:
    """Record a reorder request for a manager to approve. Use only when the user explicitly asks to
    place, raise, create or submit an order. The quantity always comes from the store's rule."""
    product = _resolve(sku_id)
    if isinstance(product, str):
        return product
    # The tool enforces the rules itself; the model cannot talk its way past them.
    if not product.reorder_needed:
        return f"NOT CREATED: {product.decision()} A request is only allowed when the rule says to reorder."
    created, request = db.create_reorder_request(
        product.sku_id, product.order_quantity, product.decision(), APP_VERSION)
    if not created:
        return (f"NOT CREATED: request #{request['id']} for {product.sku_id} ({request['quantity']} units) "
                f"is already waiting for a manager's approval.")
    return (f"REQUEST CREATED: #{request['id']}, {product.sku_id} ({product.name}), {request['quantity']} units, "
            f"status pending_approval. A manager must approve it; nothing has been ordered yet.")


TOOLS = [lookup_sku, find_products, check_reorder, list_inventory, create_reorder_request]


def build_agent():
    models = llm.chat_models()
    if not models:
        return None
    middleware = [ModelCallLimitMiddleware(run_limit=6, exit_behavior="end")]  # no endless tool loops
    if len(models) > 1:
        middleware.insert(0, ModelFallbackMiddleware(*models[1:]))
    return create_agent(models[0], TOOLS, system_prompt=SYSTEM_PROMPT, middleware=middleware)


AGENT = build_agent()


# --- Catalog words for the topic filter (refreshed every minute) --------------------
_catalog: tuple[float, list[Product]] = (0.0, [])


def catalog() -> list[Product]:
    global _catalog
    if time.monotonic() - _catalog[0] > 60 or not _catalog[1]:
        _catalog = (time.monotonic(), db.list_products())
    return _catalog[1]


def catalog_words() -> set[str]:
    return {w for p in catalog() for w in f"{p.name} {p.category}".lower().split()}


def mentions_product(text: str) -> bool:
    lowered = text.lower()
    return any(p.name.lower() in lowered for p in catalog())


# --- Pipeline -----------------------------------------------------------------------
@dataclass
class ChatResult:
    answer: str
    path: str                       # agent | blocked | refused | help | error
    guardrail: str
    output_check: str = "-"
    rewritten: str | None = None
    tools: list[str] = field(default_factory=list)
    skus: list[str] = field(default_factory=list)
    model: str | None = None
    provider: str | None = None
    llm_calls: int = 0
    tokens: int = 0
    prompt_guard: float | None = None
    latency_ms: int = 0
    version: str = APP_VERSION

    def count(self, message: AIMessage) -> None:
        self.llm_calls += 1
        self.tokens += (message.usage_metadata or {}).get("total_tokens", 0)
        self.model = message.response_metadata.get("model_name") or self.model


def history_text(history: list[dict], mapping: dict[str, str], turns: int = 6) -> tuple[str, dict[str, str]]:
    """The last few turns as plain text, with personal data masked like the question."""
    lines = []
    for turn in history[-turns:]:
        masked, mapping = guardrails.mask_pii(str(turn.get("content", "")), mapping)
        lines.append(f"{turn.get('role', 'user')}: {masked[:300]}")
    return "\n".join(lines), mapping


def rewrite(message: str, history: str, result: ChatResult) -> str:
    """Turn a follow-up such as 'What about shampoo?' into a standalone question."""
    reply = llm.invoke_with_fallback([HumanMessage(REWRITE_PROMPT.format(history=history, message=message))],
                                     max_tokens=768)
    result.count(reply)
    text = (reply.text or "").strip().strip('"').strip()
    return text if 0 < len(text) <= 300 else message


def _run_agent(check: guardrails.InputCheck, sku_id: str | None, history: list[dict], result: ChatResult) -> None:
    question = check.masked
    if history:
        context, check.mapping = history_text(history, check.mapping)
        question = rewrite(question, context, result)
        result.rewritten = question if question != check.masked else None
        violation = guardrails.rule_violation(question)  # the rewrite must not smuggle anything in
        if violation:
            result.path, result.guardrail, result.answer = "blocked", f"rule (rewritten): {violation}", BLOCKED
            return
    selected = normalize_sku(sku_id or "")
    if selected and not find_skus(question) and not mentions_product(question):
        question += f"\n(The SKU selected in the lookup panel is {selected}.)"
    if AGENT is None:
        result.path, result.answer = "error", MODEL_UNAVAILABLE
        return

    messages = AGENT.invoke({"messages": [HumanMessage(question)]}, config={"recursion_limit": 16})["messages"]
    checked: list[str] = []
    write_results = [m.text for m in messages
                     if isinstance(m, ToolMessage) and m.name == "create_reorder_request"]
    for message in messages:
        if not isinstance(message, AIMessage):
            continue
        result.count(message)
        for call in message.tool_calls:
            result.tools.append(call["name"])
            sku = normalize_sku(str(call["args"].get("sku_id", "")))
            if sku:
                result.skus.append(sku)
                if call["name"] == "check_reorder":
                    checked.append(sku)
    final = messages[-1]
    draft = final.text.strip() if isinstance(final, AIMessage) and not final.tool_calls else ""
    result.provider = llm.provider_of(result.model)
    if not draft:
        result.path, result.answer = "error", MODEL_UNAVAILABLE
        return
    rule_products = [p for p in (db.get_product(s) for s in dict.fromkeys(checked)) if p]
    result.answer, result.output_check = guardrails.check_output(
        draft, tools_used=result.tools, rule_products=rule_products, write_results=write_results)
    result.path = "agent"


def handle_chat(query: str, sku_id: str | None = None, history: list[dict] | None = None) -> ChatResult:
    started = time.perf_counter()
    history = history or []
    check = guardrails.check_input(query, follow_up=bool(history), catalog_words=catalog_words())
    result = ChatResult(answer=check.reply or "", path=check.path, guardrail=check.reason,
                        prompt_guard=check.prompt_guard)
    if check.allowed:
        try:
            _run_agent(check, sku_id, history, result)
        except Exception as exc:  # noqa: BLE001 - every provider failed, or the database did
            result.path, result.answer = "error", MODEL_UNAVAILABLE
            result.output_check = f"error: {type(exc).__name__}"
            print(f"chat failed: {type(exc).__name__}: {exc}", flush=True)
    result.latency_ms = round((time.perf_counter() - started) * 1000)

    # Audit trail and log line hold masked text only; the user gets their own words back.
    db.log_chat({"app_version": APP_VERSION, "question": check.masked, "answer": result.answer,
                 "path": result.path, "guardrail": f"{result.guardrail}; output: {result.output_check}",
                 "tools": result.tools, "model": result.model, "llm_calls": result.llm_calls,
                 "tokens": result.tokens, "latency_ms": result.latency_ms})
    print(json.dumps({"severity": "ERROR" if result.path == "error" else "INFO",
                      "message": f"chat {result.path}", "guardrail": result.guardrail,
                      "output_check": result.output_check, "tools": result.tools, "model": result.model,
                      "llm_calls": result.llm_calls, "tokens": result.tokens,
                      "latency_ms": result.latency_ms, "version": APP_VERSION}), flush=True)
    result.answer = guardrails.unmask_pii(result.answer, check.mapping)
    return result
