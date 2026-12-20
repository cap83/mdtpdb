# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Create and populate the RustDuckStore e-commerce demo database.

The demo models an online store: customers, products, orders, order items and
returns. Web event analytics is an optional companion schema.

Example (local docker-compose ports):

    python examples/rustduckstore/load_demo.py \
        --pg-port 55432 --flight-uri grpc://127.0.0.1:58815 \
        --reset --with-web-events

Flight does not execute catalog DDL, so the script uses psycopg for database,
schema, table and view creation and Arrow Flight for bulk data loading.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import psycopg

from mdtpdb_client import MdtpFlightClient
from rustduckstore_data import build_tables

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEMO_DATABASE = "rustduckstore"

TABLES = {
    ("sales", "customers"): """
        CREATE TABLE IF NOT EXISTS sales.customers (
            customer_id BIGINT,
            email VARCHAR,
            first_name VARCHAR,
            last_name VARCHAR,
            country VARCHAR,
            city VARCHAR,
            segment VARCHAR,
            signup_date DATE,
            is_active BOOLEAN
        )
    """,
    ("sales", "products"): """
        CREATE TABLE IF NOT EXISTS sales.products (
            product_id BIGINT,
            sku VARCHAR,
            name VARCHAR,
            category VARCHAR,
            subcategory VARCHAR,
            unit_price DOUBLE,
            unit_cost DOUBLE,
            launched_at DATE,
            is_active BOOLEAN
        )
    """,
    ("sales", "orders"): """
        CREATE TABLE IF NOT EXISTS sales.orders (
            order_id BIGINT,
            customer_id BIGINT,
            order_date DATE,
            order_ts TIMESTAMP,
            status VARCHAR,
            channel VARCHAR,
            shipping_country VARCHAR,
            currency VARCHAR
        )
    """,
    ("sales", "order_items"): """
        CREATE TABLE IF NOT EXISTS sales.order_items (
            order_id BIGINT,
            line_no INTEGER,
            product_id BIGINT,
            quantity INTEGER,
            unit_price DOUBLE,
            discount_pct DOUBLE,
            line_total DOUBLE
        )
    """,
    ("sales", "returns"): """
        CREATE TABLE IF NOT EXISTS sales.returns (
            return_id BIGINT,
            order_id BIGINT,
            line_no INTEGER,
            product_id BIGINT,
            return_date DATE,
            reason VARCHAR,
            quantity INTEGER,
            refund_amount DOUBLE
        )
    """,
    ("web", "page_events"): """
        CREATE TABLE IF NOT EXISTS web.page_events (
            event_id BIGINT,
            event_time TIMESTAMP,
            event_date DATE,
            customer_id BIGINT,
            session_id VARCHAR,
            event_type VARCHAR,
            page_path VARCHAR,
            product_id BIGINT,
            device VARCHAR,
            country VARCHAR,
            referrer VARCHAR
        ) PARTITION BY RANGE (event_date)
    """,
}

VIEWS = {
    "monthly_revenue": """
        CREATE VIEW analytics.monthly_revenue AS
        SELECT
            CAST(date_trunc('month', o.order_date) AS DATE) AS month,
            COUNT(DISTINCT o.order_id) AS orders,
            SUM(oi.quantity) AS units,
            ROUND(SUM(oi.line_total), 2) AS revenue
        FROM sales.orders AS o
        JOIN sales.order_items AS oi ON oi.order_id = o.order_id
        WHERE o.status = 'completed'
        GROUP BY CAST(date_trunc('month', o.order_date) AS DATE)
    """,
    "product_performance": """
        CREATE VIEW analytics.product_performance AS
        SELECT
            p.product_id,
            p.name,
            p.category,
            SUM(oi.quantity) AS units,
            ROUND(SUM(oi.line_total), 2) AS revenue
        FROM sales.order_items AS oi
        JOIN sales.orders AS o ON o.order_id = oi.order_id
        JOIN sales.products AS p ON p.product_id = oi.product_id
        WHERE o.status = 'completed'
        GROUP BY p.product_id, p.name, p.category
    """,
    "customer_value": """
        CREATE VIEW analytics.customer_value AS
        SELECT
            c.customer_id,
            c.email,
            c.country,
            c.segment,
            COUNT(DISTINCT o.order_id) AS orders,
            ROUND(SUM(oi.line_total), 2) AS revenue,
            MAX(o.order_date) AS last_order_date
        FROM sales.customers AS c
        LEFT JOIN sales.orders AS o
            ON o.customer_id = c.customer_id AND o.status = 'completed'
        LEFT JOIN sales.order_items AS oi ON oi.order_id = o.order_id
        GROUP BY c.customer_id, c.email, c.country, c.segment
    """,
}

WEB_VIEW = """
    CREATE VIEW analytics.web_funnel AS
    SELECT
        event_type,
        COUNT(*) AS events,
        COUNT(DISTINCT session_id) AS sessions,
        COUNT(DISTINCT customer_id) AS customers
    FROM web.page_events
    GROUP BY event_type
"""


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-host", default="127.0.0.1")
    parser.add_argument("--pg-port", type=int, default=5432)
    parser.add_argument("--pg-sslmode", default="disable")
    parser.add_argument("--flight-uri", default="grpc://127.0.0.1:8815")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--database", default=DEMO_DATABASE)
    parser.add_argument(
        "--admin-database",
        default="main",
        help="existing database used for CREATE/DROP DATABASE",
    )
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--seed", type=int, default=2025)
    parser.add_argument(
        "--with-web-events",
        action="store_true",
        help="also create the web.page_events schema and load page events",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="drop and recreate the demo database before loading",
    )
    parser.add_argument("--tls-ca", type=Path)
    return parser.parse_args(argv)


def _identifier(value: str) -> str:
    if not IDENTIFIER_RE.fullmatch(value):
        raise SystemExit(f"invalid SQL identifier: {value!r}")
    return value


def _connect(args, database: str):
    return psycopg.connect(
        host=args.pg_host,
        port=args.pg_port,
        user=args.user,
        password=args.password,
        dbname=database,
        sslmode=args.pg_sslmode,
        autocommit=True,
        connect_timeout=10,
    )


def _create_database(args) -> None:
    database = _identifier(args.database)
    admin_database = _identifier(args.admin_database)
    if database == admin_database:
        raise SystemExit("--database and --admin-database must differ")
    with _connect(args, admin_database) as admin:
        if args.reset:
            admin.execute(f"DROP DATABASE IF EXISTS {database}")
        admin.execute(f"CREATE DATABASE IF NOT EXISTS {database}")


def _create_objects(args, with_web_events: bool) -> None:
    with _connect(args, args.database) as conn:
        for schema in ("sales", "analytics"):
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        if with_web_events:
            conn.execute("CREATE SCHEMA IF NOT EXISTS web")

        for (schema, table), ddl in TABLES.items():
            if schema == "web" and not with_web_events:
                continue
            conn.execute(ddl)

        if with_web_events:
            conn.execute(
                "ALTER TABLE web.page_events SET PARTITION INTERVAL '1 month'"
            )

        for name, ddl in VIEWS.items():
            conn.execute(f"DROP VIEW IF EXISTS analytics.{name}")
            conn.execute(ddl)
        if with_web_events:
            conn.execute("DROP VIEW IF EXISTS analytics.web_funnel")
            conn.execute(WEB_VIEW)


def _load_tables(args, tables) -> None:
    if ("web", "page_events") in tables:
        # Flight overwrite is intentionally unsupported for partitioned
        # tables; start a clean append batch instead.
        with _connect(args, args.database) as conn:
            conn.execute("TRUNCATE TABLE web.page_events")
    tls_root = args.tls_ca.read_bytes() if args.tls_ca else None
    with MdtpFlightClient(args.flight_uri, tls_root_certs=tls_root) as client:
        health = client.health()
        print(f"server version={health['version']} sessions={health['sessions']}")
        client.login(
            user=args.user,
            password=args.password,
            database=args.database,
        )
        for (schema, table), data in tables.items():
            result = client.put(
                data,
                table,
                database=args.database,
                schema=schema,
                mode=("append" if schema == "web" else "overwrite"),
            )
            print(
                f"loaded {schema}.{table}: "
                f"{result.get('rows', data.num_rows)} rows"
            )


def _verify(args, tables) -> None:
    with _connect(args, args.database) as conn:
        for (schema, table) in tables:
            count = conn.execute(
                f"SELECT count(*) FROM {schema}.{table}"
            ).fetchone()[0]
            print(f"verified {schema}.{table}: {count} rows")


def main(argv=None) -> int:
    args = parse_args(argv)
    if not IDENTIFIER_RE.fullmatch(args.database):
        raise SystemExit(f"invalid database name: {args.database!r}")
    if args.scale <= 0:
        raise SystemExit("--scale must be positive")

    tables = build_tables(
        scale=args.scale,
        seed=args.seed,
        with_web_events=args.with_web_events,
    )
    print("RustDuckStore demo rows:")
    for (schema, table), data in tables.items():
        print(f"  {schema}.{table}: {data.num_rows}")

    _create_database(args)
    _create_objects(args, args.with_web_events)
    _load_tables(args, tables)
    _verify(args, tables)
    print(
        f"\nDemo ready. Connect over PostgreSQL to database {args.database!r}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
