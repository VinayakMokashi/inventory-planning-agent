"""Postgres access: one small connection pool and plain SQL.

The backend never owns the data. It only holds DATABASE_URL, which points at
the local docker-compose Postgres or at Cloud SQL through Cloud Run's built-in
connector (a Unix socket under /cloudsql/).
"""

from __future__ import annotations

import difflib
import os

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from inventory import Product

_pool: ConnectionPool | None = None

PRODUCT_COLUMNS = "sku_id, name, category, current_stock, avg_daily_demand, lead_time_days, updated_at"


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            os.environ["DATABASE_URL"],
            min_size=1,
            max_size=4,
            timeout=10,
            kwargs={"row_factory": dict_row, "connect_timeout": 5},
            check=ConnectionPool.check_connection,  # replace connections the server closed while idle
            open=True,
        )
    return _pool


def _product(row: dict) -> Product:
    return Product(
        sku_id=row["sku_id"],
        name=row["name"],
        category=row["category"],
        current_stock=int(row["current_stock"]),
        avg_daily_demand=float(row["avg_daily_demand"]),
        lead_time_days=int(row["lead_time_days"]),
        updated_at=row["updated_at"],
    )


def ping() -> bool:
    try:
        with pool().connection() as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


def get_product(sku_id: str) -> Product | None:
    with pool().connection() as conn:
        row = conn.execute(f"SELECT {PRODUCT_COLUMNS} FROM products WHERE sku_id = %s", (sku_id,)).fetchone()
    return _product(row) if row else None


def list_products() -> list[Product]:
    with pool().connection() as conn:
        rows = conn.execute(f"SELECT {PRODUCT_COLUMNS} FROM products ORDER BY sku_id").fetchall()
    return [_product(r) for r in rows]


def search_products(text: str, limit: int = 5) -> list[Product]:
    """Products whose name or category matches the text; close spellings as a fallback."""
    products = list_products()
    needle = text.strip().lower().rstrip("s")
    hits = [p for p in products if needle and (needle in p.name.lower() or needle in p.category.lower())]
    if not hits:
        names = {p.name.lower(): p for p in products}
        hits = [names[n] for n in difflib.get_close_matches(text.strip().lower(), list(names), n=limit, cutoff=0.6)]
    return hits[:limit]


def create_reorder_request(sku_id: str, quantity: int, reason: str, app_version: str) -> tuple[bool, dict]:
    """(created, request). A second request for a SKU that already has a pending
    one is refused by the database's unique index, and the pending one is returned."""
    with pool().connection() as conn:
        row = conn.execute(
            """INSERT INTO reorder_requests (sku_id, quantity, reason, app_version)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (sku_id) WHERE status = 'pending_approval' DO NOTHING
               RETURNING id, sku_id, quantity, status, created_at""",
            (sku_id, quantity, reason, app_version),
        ).fetchone()
        if row:
            return True, row
        existing = conn.execute(
            """SELECT id, sku_id, quantity, status, created_at FROM reorder_requests
               WHERE sku_id = %s AND status = 'pending_approval'""",
            (sku_id,),
        ).fetchone()
    return False, existing


def list_reorder_requests(limit: int = 20) -> list[dict]:
    with pool().connection() as conn:
        return conn.execute(
            """SELECT r.id, r.sku_id, p.name, r.quantity, r.status, r.app_version, r.created_at
               FROM reorder_requests r JOIN products p USING (sku_id)
               ORDER BY r.created_at DESC LIMIT %s""",
            (limit,),
        ).fetchall()


def log_chat(record: dict) -> None:
    """Write one audit row. Never let a logging problem break the answer."""
    try:
        with pool().connection() as conn:
            conn.execute(
                """INSERT INTO chat_audit (app_version, question, answer, path, guardrail, tools,
                                           model, llm_calls, tokens, latency_ms)
                   VALUES (%(app_version)s, %(question)s, %(answer)s, %(path)s, %(guardrail)s, %(tools)s,
                           %(model)s, %(llm_calls)s, %(tokens)s, %(latency_ms)s)""",
                record,
            )
    except Exception as exc:  # noqa: BLE001
        print(f"audit log write failed: {type(exc).__name__}: {exc}", flush=True)


def audit_count() -> int:
    with pool().connection() as conn:
        return int(conn.execute("SELECT count(*) AS n FROM chat_audit").fetchone()["n"])
