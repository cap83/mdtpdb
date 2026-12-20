# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Retire RoastDuckStore fact partitions older than a given month.

All facts are month-partitioned in the Kimball demo. Retention therefore drops
old partitions and never touches the dimensions.
"""

from __future__ import annotations

import argparse
from datetime import date

import psycopg

from load_month import month_bounds

FACTS = {
    "fact_sales": "order_date",
    "fact_returns": "return_date",
    "fact_page_events": "event_date",
}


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
    parser.add_argument("--database", default="roastduckstore")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def _connect(args):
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


def _table_exists(conn, table: str) -> bool:
    return bool(
        conn.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'dwh' "
            f"AND table_name = '{table}'"
        ).fetchone()[0]
    )


def _old_partitions(
    conn, table: str, cutoff: date, database: str
) -> list[tuple[str, str]]:
    escaped_database = database.replace("'", "''")
    rows = conn.execute(
        "SELECT partition_name, upper_bound FROM mdp.table_partitions "
        f"WHERE database_name = '{escaped_database}' "
        f"AND table_name = '{table}' AND state = 'active' "
        "ORDER BY upper_bound"
    ).fetchall()
    result = []
    for name, upper in rows:
        if upper is not None and str(upper) <= cutoff.isoformat():
            result.append((name, str(upper)))
    return result


def _old_rows(conn, table: str, cutoff_sql: str) -> int:
    date_column = FACTS[table]
    return conn.execute(
        f"SELECT count(*) FROM dwh.{table} "
        f"WHERE {date_column} < DATE '{cutoff_sql}'"
    ).fetchone()[0]


def main(argv=None) -> int:
    args = parse_args(argv)
    start, _ = month_bounds(args.before_month)
    cutoff_sql = start.isoformat()
    print(f"retire dwh facts before {cutoff_sql}")

    with _connect(args) as conn:
        existing = {
            table: _table_exists(conn, table) for table in FACTS
        }
        partitions = {
            table: _old_partitions(conn, table, start, args.database)
            for table, present in existing.items()
            if present
        }
        for table in FACTS:
            if not existing[table]:
                print(f"{table}: table not present, skipped")
                continue
            print(
                f"{table}: old rows={_old_rows(conn, table, cutoff_sql)}, "
                f"old partitions="
                f"{[name for name, _ in partitions.get(table, [])] or '(none)'}"
            )
        if args.dry_run:
            print("dry run: nothing dropped")
            return 0

        for table in FACTS:
            for name, _upper in partitions.get(table, []):
                conn.execute(
                    f"ALTER TABLE dwh.{table} DROP PARTITION {name}"
                )
                print(f"dropped dwh.{table}.{name}")

        for table in FACTS:
            if existing[table]:
                print(
                    f"{table}: remaining old rows="
                    f"{_old_rows(conn, table, cutoff_sql)}"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
