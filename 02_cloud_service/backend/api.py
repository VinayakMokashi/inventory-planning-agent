"""FastAPI backend: the only part that can reach the database and the model.

Every route needs the X-API-Key header. On Cloud Run the service is also
internal-only and accepts only the frontend's Google identity, so the key is
the last of three locks rather than the only one.

    GET  /health          database check (200 = Postgres answered)
    GET  /skus            the whole catalog with each product's reorder decision
    GET  /skus/{sku_id}   one product: the fast path, a plain database read, no model
    GET  /reorders        reorder requests the agent recorded, newest first
    POST /chat            {"query": ..., "sku_id": optional, "history": optional}: the agent
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from collections import deque
from datetime import date
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import agent
import db
import llm
from inventory import normalize_sku
from prompts import RATE_LIMITED

API_KEY = os.getenv("API_KEY", "")
if len(API_KEY) < 8:
    raise RuntimeError("API_KEY must be set (8+ characters); the backend refuses to start without it.")
APP_VERSION = os.getenv("APP_VERSION", "local")
SHOW_DOCS = os.getenv("API_DOCS") == "1"  # interactive /docs only when asked for (local runs)

app = FastAPI(title="Inventory Planning Agent API", version=APP_VERSION,
              docs_url="/docs" if SHOW_DOCS else None, redoc_url=None,
              openapi_url="/openapi.json" if SHOW_DOCS else None)


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if not x_api_key or not secrets.compare_digest(x_api_key.encode(), API_KEY.encode()):
        raise HTTPException(status_code=401, detail="Missing or wrong X-API-Key header.")


class RateLimiter:
    """Caps chat requests per minute and per day, so a public page can't run up model costs."""

    def __init__(self, per_minute: int, per_day: int) -> None:
        self.per_minute, self.per_day = per_minute, per_day
        self.recent: deque[float] = deque()
        self.day, self.today_count = date.today(), 0
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            now = time.monotonic()
            while self.recent and now - self.recent[0] > 60:
                self.recent.popleft()
            if date.today() != self.day:
                self.day, self.today_count = date.today(), 0
            if len(self.recent) >= self.per_minute or self.today_count >= self.per_day:
                return False
            self.recent.append(now)
            self.today_count += 1
            return True


limiter = RateLimiter(int(os.getenv("CHAT_LIMIT_PER_MINUTE", "20")), int(os.getenv("CHAT_LIMIT_PER_DAY", "500")))


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class ChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    sku_id: str | None = Field(default=None, max_length=20)
    history: list[Turn] = Field(default_factory=list, max_length=20)


class ChatResponse(BaseModel):
    answer: str
    path: str
    guardrail: str
    output_check: str
    rewritten: str | None
    tools: list[str]
    skus: list[str]
    model: str | None
    provider: str | None
    llm_calls: int
    tokens: int
    prompt_guard: float | None
    latency_ms: int
    version: str


@app.get("/health", dependencies=[Depends(require_api_key)])
def health():
    database = "ok" if db.ping() else "unreachable"
    body = {"status": "ok" if database == "ok" else "error", "database": database,
            "version": APP_VERSION, "models": llm.describe(),
            "prompt_guard": "off" if os.getenv("PROMPT_GUARD", "on").lower() == "off" else "on"}
    return JSONResponse(body, status_code=200 if database == "ok" else 503)


@app.get("/skus", dependencies=[Depends(require_api_key)])
def list_skus():
    return [p.to_dict() for p in db.list_products()]


@app.get("/skus/{sku_id}", dependencies=[Depends(require_api_key)])
def get_sku(sku_id: str):
    sku = normalize_sku(sku_id)
    product = db.get_product(sku) if sku else None
    if product is None:
        raise HTTPException(status_code=404, detail=f"No SKU '{sku_id}'. Ids look like SKU001.")
    return product.to_dict()


@app.get("/reorders", dependencies=[Depends(require_api_key)])
def list_reorders(limit: int = 20):
    rows = db.list_reorder_requests(max(1, min(limit, 100)))
    return [{**r, "created_at": r["created_at"].isoformat()} for r in rows]


@app.post("/chat", response_model=ChatResponse, dependencies=[Depends(require_api_key)])
def chat(request: ChatRequest):
    if not limiter.allow():
        raise HTTPException(status_code=429, detail=RATE_LIMITED)
    result = agent.handle_chat(request.query, request.sku_id, [t.model_dump() for t in request.history])
    return ChatResponse(**result.__dict__)
