"""Build the synthetic "NorthwindLite" shop database used by SchemaDoctor.

The schema deliberately contains anti-patterns the agent should find:

* ``orders.customer_id`` is a foreign key with **no index**.
* ``orders.created_at`` is heavily filtered/sorted on but **unindexed**.
* ``order_items`` has **no primary key**.
* ``shipments.tracking_customer_ref`` stores a numeric identifier as TEXT.
* ``products`` has two **duplicate indexes** on ``sku``.
* ``audit_log`` is a wide table with 24 columns.

Everything here is fictional. Run ``python -m data.seed_toy_db`` (or
``make seed``) to (re)create ``data/shop.db``.
"""

from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path

DATA_DIR = Path(__file__).parent
DB_PATH = DATA_DIR / "shop.db"
SLOW_LOG_PATH = DATA_DIR / "slow_query_log.json"

SCHEMA_SQL = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL,
    full_name TEXT NOT NULL,
    phone TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    category TEXT NOT NULL
);
CREATE INDEX idx_products_sku ON products(sku);
CREATE INDEX idx_products_sku_dup ON products(sku);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER REFERENCES customers(id),
    status TEXT NOT NULL,
    total_cents INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE order_items (
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL
);
CREATE INDEX idx_order_items_order ON order_items(order_id);

CREATE TABLE shipments (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    tracking_customer_ref TEXT NOT NULL,
    carrier TEXT NOT NULL,
    shipped_at TEXT
);
CREATE INDEX idx_shipments_order ON shipments(order_id);

CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY,
    actor TEXT, action TEXT, entity TEXT, entity_id INTEGER, occurred_at TEXT,
    c01 TEXT, c02 TEXT, c03 TEXT, c04 TEXT, c05 TEXT, c06 TEXT, c07 TEXT, c08 TEXT,
    c09 TEXT, c10 TEXT, c11 TEXT, c12 TEXT, c13 TEXT, c14 TEXT, c15 TEXT, c16 TEXT,
    c17 TEXT, c18 TEXT
);
"""

FIRST = ["Ada", "Grace", "Linus", "Barbara", "Edsger", "Margaret", "Ken", "Radia"]
LAST = ["Lovelace", "Hopper", "Torvalds", "Liskov", "Dijkstra", "Hamilton", "Thompson", "Perlman"]
CATEGORIES = ["books", "toys", "garden", "kitchen", "audio"]
STATUSES = ["pending", "paid", "shipped", "cancelled"]


def _slow_query_log() -> list[dict]:
    """Synthetic slow query log. Literals intentionally contain fake PII."""
    return [
        {
            "query_id": "q1",
            "sql": "SELECT * FROM orders WHERE customer_id = 4821 ORDER BY created_at DESC LIMIT 20",
            "mean_duration_ms": 842.5,
            "calls": 12_400,
            "rows_examined": 50_000,
        },
        {
            "query_id": "q2",
            "sql": "SELECT c.id, c.email FROM customers c JOIN orders o ON o.customer_id = c.id "
            "WHERE c.email = 'ada.lovelace@example.com'",
            "mean_duration_ms": 610.0,
            "calls": 3_200,
            "rows_examined": 55_000,
        },
        {
            "query_id": "q3",
            "sql": "SELECT COUNT(*) FROM orders WHERE created_at >= '2026-11-01' AND status = 'paid'",
            "mean_duration_ms": 455.2,
            "calls": 8_900,
            "rows_examined": 50_000,
        },
        {
            "query_id": "q4",
            "sql": "SELECT * FROM shipments WHERE tracking_customer_ref = '4821'",
            "mean_duration_ms": 388.0,
            "calls": 2_100,
            "rows_examined": 30_000,
        },
        {
            "query_id": "q5",
            "sql": "UPDATE customers SET phone = '+1-555-0100' WHERE email = 'grace.hopper@example.com'",
            "mean_duration_ms": 120.0,
            "calls": 40,
            "rows_examined": 5_000,
        },
    ]


def build(db_path: Path = DB_PATH, seed: int = 7) -> Path:
    """Create the toy database from scratch and write the slow query log."""
    rng = random.Random(seed)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)

    customers = [
        (
            i,
            f"user{i}@example.com",
            f"{rng.choice(FIRST)} {rng.choice(LAST)}",
            f"+1-555-{rng.randint(1000, 9999)}",
            f"2026-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
        )
        for i in range(1, 5001)
    ]
    conn.executemany("INSERT INTO customers VALUES (?,?,?,?,?)", customers)

    products = [
        (i, f"SKU-{i:05d}", f"Product {i}", rng.randint(199, 19999), rng.choice(CATEGORIES))
        for i in range(1, 501)
    ]
    conn.executemany("INSERT INTO products VALUES (?,?,?,?,?)", products)

    orders = [
        (
            i,
            rng.randint(1, 5000),
            rng.choice(STATUSES),
            rng.randint(500, 50000),
            f"2026-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
        )
        for i in range(1, 50_001)
    ]
    conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", orders)

    items = [
        (rng.randint(1, 50_000), rng.randint(1, 500), rng.randint(1, 5), rng.randint(199, 19999))
        for _ in range(120_000)
    ]
    conn.executemany("INSERT INTO order_items VALUES (?,?,?,?)", items)

    shipments = [
        (i, i, str(rng.randint(1, 5000)), rng.choice(["UPS", "DHL", "USPS"]), "2026-06-01")
        for i in range(1, 30_001)
    ]
    conn.executemany("INSERT INTO shipments VALUES (?,?,?,?,?)", shipments)
    conn.commit()
    conn.close()

    SLOW_LOG_PATH.write_text(json.dumps(_slow_query_log(), indent=2))
    return db_path


if __name__ == "__main__":
    path = build()
    print(f"Seeded {path} and {SLOW_LOG_PATH}")
