# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Retire RustDuckStore data older than a given month.

Sales tables are regular managed tables in this demo, so their old rows are
removed through permanent DML with WAIT. The optional web.event table is
RANGE-partitioned by month, so its old months are removed by dropping the
matching partitions.
"""

from __future__ import annotations

import argparse
from datetime import date

import psycopg

from load_month import month_bounds


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--before-month",
        required=True,
        help="delete data whose month is before YYYY-MM (for example 2025-02)",
    )
    parser.add_argument("--pg-host", default="127.0.0.1")
    parser.add_argument("--pg-port", type=int, default=5432)
    parser.add_argument("--pg-sslmode", default="disable")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--database", default="rustduckstore")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def _conn(args):
    return psycopg.connect(
        host=args.pg_host,
        port=args.pg_port,
        user=args.user,
        password=args.password,
        dbname=args.database,
        sslmode=args.pg_sslmode,
        autocommit=True,
        connect_timeout=10,
    )


def _old_partitions(conn, cutoff: date) -> list[tuple[str, str]]:
    try:
        rows = conn.execute(
            "SELECT partition_name, upper_bound FROM mdp.table_partitions "
            "WHERE table_name = 'page_events' AND state = 'active' "
            "ORDER BY upper_bound"
        ).fetchall()
    except psycopg.Error:
        return []
    result = []
    for name, upper in rows:
        if upper is not None and str(upper) <= cutoff.isoformat():
            result.append((name, str(upper)))
    return result


def _counts(conn, cutoff_sql: str) -> dict[str, int]:
    counts = {}
    for label, sql in [
        (
            "orders",
            "SELECT count(*) FROM sales.orders "
            f"WHERE order_date < DATE '{cutoff_sql}'",
        ),
        (
            "order_items",
            "SELECT count(*) FROM sales.order_items oi "
            "JOIN sales.orders o ON o.order_id = oi.order_id "
            f"WHERE o.order_date < DATE '{cutoff_sql}'",
        ),
        (
            "returns",
            "SELECT count(*) FROM sales.returns r "
            "JOIN sales.orders o ON o.order_id = r.order_id "
            f"WHERE o.order_date < DATE '{cutoff_sql}'",
        ),
    ]:
        counts[label] = conn.execute(sql).fetchone()[0]
    return counts


def main(argv=None) -> int:
    args = parse_args(argv)
    start, _ = month_bounds(args.before_month)
    cutoff_sql = start.isoformat()
    print(f"retire data before {cutoff_sql}")

    with _conn(args) as conn:
        counts = _counts(conn, cutoff_sql)
        partitions = _old_partitions(conn, start)
        print("old sales rows:", counts)
        print(
            "old web partitions:",
            [name for name, _ in partitions] or "(none)",
        )
        if args.dry_run:
            print("dry run: nothing deleted")
            return 0

        if counts["returns"]:
            result = conn.execute(
                "DELETE FROM sales.returns "
                "WHERE order_id IN (SELECT order_id FROM sales.orders "
                f"WHERE order_date < DATE '{cutoff_sql}') WAIT 300"
            ).fetchone()
            print("deleted returns:", result)
        if counts["order_items"]:
            result = conn.execute(
                "DELETE FROM sales.order_items "
                "WHERE order_id IN (SELECT order_id FROM sales.orders "
                f"WHERE order_date < DATE '{cutoff_sql}') WAIT 300"
            ).fetchone()
            print("deleted order_items:", result)
        if counts["orders"]:
            result = conn.execute(
                "DELETE FROM sales.orders "
                f"WHERE order_date < DATE '{cutoff_sql}' WAIT 300"
            ).fetchone()
            print("deleted orders:", result)

        for name, _upper in partitions:
            conn.execute(f"ALTER TABLE web.page_events DROP PARTITION {name}")
            print(f"dropped partition web.page_events.{name}")

        remaining = _counts(conn, cutoff_sql)
        print("remaining old sales rows:", remaining)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
