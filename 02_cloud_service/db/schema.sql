-- Inventory Planning Agent: tables and sample data (PostgreSQL 16).
--
-- backend/init_db.py runs this whole file every time the backend starts.
-- Every statement is safe to repeat: tables are created only if missing and
-- sample rows only if absent, so restarts and new versions never wipe data.

CREATE TABLE IF NOT EXISTS products (
    sku_id           TEXT PRIMARY KEY CHECK (sku_id ~ '^SKU[0-9]{3}$'),
    name             TEXT NOT NULL UNIQUE,
    category         TEXT NOT NULL,
    current_stock    INTEGER NOT NULL CHECK (current_stock >= 0),
    avg_daily_demand NUMERIC(8, 2) NOT NULL CHECK (avg_daily_demand >= 0),
    lead_time_days   INTEGER NOT NULL CHECK (lead_time_days > 0),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The agent's only write action. It records a request; a person approves it.
CREATE TABLE IF NOT EXISTS reorder_requests (
    id          BIGSERIAL PRIMARY KEY,
    sku_id      TEXT NOT NULL REFERENCES products (sku_id),
    quantity    INTEGER NOT NULL CHECK (quantity > 0),
    reason      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending_approval'
                CHECK (status IN ('pending_approval', 'approved', 'rejected')),
    app_version TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- At most one open request per product, enforced by the database itself.
CREATE UNIQUE INDEX IF NOT EXISTS reorder_requests_one_pending
    ON reorder_requests (sku_id) WHERE status = 'pending_approval';

-- Audit trail: one row per chat request. Personal data is masked before it is stored.
CREATE TABLE IF NOT EXISTS chat_audit (
    id          BIGSERIAL PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    app_version TEXT,
    question    TEXT NOT NULL,
    answer      TEXT,
    path        TEXT NOT NULL,
    guardrail   TEXT,
    tools       TEXT[] NOT NULL DEFAULT '{}',
    model       TEXT,
    llm_calls   INTEGER NOT NULL DEFAULT 0,
    tokens      INTEGER NOT NULL DEFAULT 0,
    latency_ms  INTEGER
);

-- Sample catalog: the same 19 products and numbers as 01_agent_versions/inventory.db.
-- SKU001 (toothpaste: 20 in stock, 5 a day, 4-day lead time) sits exactly at its reorder point.
INSERT INTO products (sku_id, name, category, current_stock, avg_daily_demand, lead_time_days) VALUES
    ('SKU001', 'Toothpaste',    'Personal care',  20,  5.0, 4),
    ('SKU002', 'Shampoo',       'Personal care',  15,  3.0, 5),
    ('SKU003', 'Soap',          'Personal care',  50,  8.0, 3),
    ('SKU004', 'Detergent',     'Household',      25,  4.5, 6),
    ('SKU005', 'Toilet paper',  'Household',     100, 12.0, 7),
    ('SKU006', 'Toothbrush',    'Personal care',  30,  2.0, 3),
    ('SKU007', 'Mouthwash',     'Personal care',  10,  1.0, 4),
    ('SKU008', 'Floss',         'Personal care',  20,  1.5, 5),
    ('SKU009', 'Razor',         'Personal care',  15,  0.5, 3),
    ('SKU010', 'Shaving cream', 'Personal care',  25,  1.0, 4),
    ('SKU011', 'Shaving gel',   'Personal care',  10,  0.5, 3),
    ('SKU012', 'Shaving foam',  'Personal care',  15,  1.0, 4),
    ('SKU013', 'Milk',          'Fresh food',     10,  2.0, 3),
    ('SKU014', 'Bread',         'Fresh food',     20,  1.0, 4),
    ('SKU015', 'Eggs',          'Fresh food',     30,  0.5, 3),
    ('SKU016', 'Cheese',        'Fresh food',     15,  1.0, 4),
    ('SKU017', 'Butter',        'Fresh food',     10,  0.5, 3),
    ('SKU018', 'Yogurt',        'Fresh food',     15,  1.0, 4),
    ('SKU019', 'Juice',         'Beverages',      20,  2.0, 3)
ON CONFLICT (sku_id) DO NOTHING;
