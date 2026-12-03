"""Create the tables and the sample catalog before the API starts.

The container runs `python init_db.py && uvicorn api:app ...`. The schema file
only creates what is missing, so this is safe on every start. A Postgres
advisory lock makes instances that start at the same moment take turns
instead of racing each other.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import psycopg

SCHEMA_PATH = Path(os.getenv("SCHEMA_PATH", Path(__file__).resolve().parent.parent / "db" / "schema.sql"))
LOCK_KEY = 4_242_001  # any fixed number; every instance uses the same one
ATTEMPTS = 30


def main() -> int:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5, autocommit=True) as conn:
                with conn.transaction():
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
                    conn.execute(sql)  # no parameters, so several statements may run at once
                products = conn.execute("SELECT count(*) FROM products").fetchone()[0]
                pending = conn.execute(
                    "SELECT count(*) FROM reorder_requests WHERE status = 'pending_approval'").fetchone()[0]
            print(f"init_db: schema ready ({products} products, {pending} pending reorder requests)", flush=True)
            return 0
        except psycopg.OperationalError as exc:
            reason = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            print(f"init_db: database not reachable yet ({attempt}/{ATTEMPTS}): {reason}", flush=True)
            time.sleep(2)
    print("init_db: gave up waiting for the database", file=sys.stderr, flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
