# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Load one closed month of RustDuckStore CSV source files.

The source directory contains CSV exports from the upstream store system:

    orders.csv
    order_items.csv
    returns.csv          (optional)
    page_events.csv      (optional web analytics)

CSV is converted to Arrow on the client and appended over Arrow Flight. The
loader does not create tables; load the RustDuckStore demo first. Each table
gets a deterministic Flight request_id so a retry of the same closed month is
idempotent.
"""

from __future__ import annotations

import argparse
import csv
import re
from datetime import date, datetime
from pathlib import Path

import psycopg
import pyarrow as pa

from mdtpdb_client import MdtpFlightClient

MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
TYPE_MAP = {
    "int64": pa.int64(),
    "int32": pa.int32(),
    "float64": pa.float64(),
    "str": pa.string(),
    "date": pa.date32(),
    "timestamp": pa.timestamp("us"),
}

# (schema, table) -> file and ordered column definitions.
SOURCE_TABLES = {
    ("sales", "orders"): (
        "orders.csv",
        [
            ("order_id", "int64"),
            ("customer_id", "int64"),
            ("order_date", "date"),
            ("order_ts", "timestamp"),
            ("status", "str"),
            ("channel", "str"),
            ("shipping_country", "str"),
            ("currency", "str"),
        ],
    ),
    ("sales", "order_items"): (
        "order_items.csv",
        [
            ("order_id", "int64"),
            ("line_no", "int32"),
            ("product_id", "int64"),
            ("quantity", "int32"),
            ("unit_price", "float64"),
            ("discount_pct", "float64"),
            ("line_total", "float64"),
        ],
    ),
    ("sales", "returns"): (
        "returns.csv",
        [
            ("return_id", "int64"),
            ("order_id", "int64"),
            ("line_no", "int32"),
            ("product_id", "int64"),
            ("return_date", "date"),
            ("reason", "str"),
            ("quantity", "int32"),
            ("refund_amount", "float64"),
        ],
    ),
    ("web", "page_events"): (
        "page_events.csv",
        [
            ("event_id", "int64"),
            ("event_time", "timestamp"),
            ("event_date", "date"),
            ("customer_id", "int64"),
            ("session_id", "str"),
            ("event_type", "str"),
            ("page_path", "str"),
            ("product_id", "int64"),
            ("device", "str"),
            ("country", "str"),
            ("referrer", "str"),
        ],
    ),
}

REQUIRED_FILES = {"orders.csv", "order_items.csv"}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", required=True, help="YYYY-MM, for example 2026-01")
    parser.add_argument(
        "--source-dir",
        type=Path,
        help="directory with orders.csv/order_items.csv/... (default: source/<month>)",
    )
    parser.add_argument("--pg-host", default="127.0.0.1")
    parser.add_argument("--pg-port", type=int, default=5432)
    parser.add_argument("--pg-sslmode", default="disable")
    parser.add_argument("--flight-uri", default="grpc://127.0.0.1:8815")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--database", default="rustduckstore")
    parser.add_argument("--tls-ca", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def month_bounds(month: str) -> tuple[date, date]:
    match = MONTH_RE.fullmatch(month)
    if not match:
        raise SystemExit("--month must be YYYY-MM")
    year, month_number = int(match.group(1)), int(match.group(2))
    if not 1 <= month_number <= 12:
        raise SystemExit("--month has an invalid month number")
    start = date(year, month_number, 1)
    end = date(year + (month_number == 12), 1 if month_number == 12 else month_number + 1, 1)
    return start, end


def _convert(value: str, kind: str):
    value = value.strip()
    if kind in ("int64", "int32"):
        return int(value)
    if kind == "float64":
        return float(value)
    if kind == "date":
        return date.fromisoformat(value)
    if kind == "timestamp":
        return datetime.fromisoformat(value)
    return value


def read_csv_table(path: Path, columns) -> pa.Table:
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        expected = [name for name, _ in columns]
        if reader.fieldnames != expected:
            raise SystemExit(
                f"{path.name}: expected columns {expected}, got {reader.fieldnames}"
            )
        values = {name: [] for name in expected}
        for row in reader:
            for name, kind in columns:
                values[name].append(_convert(row[name], kind))
    return pa.table(
        {
            name: pa.array(values[name], type=TYPE_MAP[kind])
            for name, kind in columns
        }
    )


def load_source(source_dir: Path, month: str) -> dict[tuple[str, str], pa.Table]:
    start, end = month_bounds(month)
    tables: dict[tuple[str, str], pa.Table] = {}
    missing = [
        name for name in REQUIRED_FILES
        if not (source_dir / name).is_file()
    ]
    if missing:
        raise SystemExit(
            f"missing required source files in {source_dir}: {', '.join(sorted(missing))}"
        )

    for (schema, table), (filename, columns) in SOURCE_TABLES.items():
        path = source_dir / filename
        if not path.is_file():
            continue
        data = read_csv_table(path, columns)
        if schema == "sales":
            if table == "orders":
                date_col = data["order_date"].to_pylist()
                bad = [v for v in date_col if not (start <= v < end)]
                if bad:
                    raise SystemExit(f"{filename}: order_date outside {month}: {bad[0]}")
                order_ids = data["order_id"].to_pylist()
                if len(order_ids) != len(set(order_ids)):
                    raise SystemExit(f"{filename}: duplicate order_id values")
            elif table == "returns":
                date_col = data["return_date"].to_pylist()
                bad = [v for v in date_col if not (start <= v < end)]
                if bad:
                    raise SystemExit(f"{filename}: return_date outside {month}: {bad[0]}")
        if schema == "web":
            date_col = data["event_date"].to_pylist()
            bad = [v for v in date_col if not (start <= v < end)]
            if bad:
                raise SystemExit(f"{filename}: event_date outside {month}: {bad[0]}")
        tables[(schema, table)] = data
    return tables


def load_tables(args, tables) -> None:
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
            request_id = f"rustduckstore:{args.month}:{schema}.{table}"
            result = client.put(
                data,
                table,
                database=args.database,
                schema=schema,
                mode="append",
                request_id=request_id,
            )
            print(
                f"loaded {schema}.{table}: "
                f"{result.get('rows', data.num_rows)} rows "
                f"request_id={request_id}"
            )


def verify(args, start: date, end: date) -> None:
    start_sql = start.isoformat()
    end_sql = end.isoformat()
    with psycopg.connect(
        host=args.pg_host,
        port=args.pg_port,
        user=args.user,
        password=args.password,
        dbname=args.database,
        sslmode=args.pg_sslmode,
        autocommit=True,
        connect_timeout=10,
    ) as conn:
        for label, sql in [
            (
                "sales.orders",
                "SELECT count(*) FROM sales.orders "
                f"WHERE order_date >= DATE '{start_sql}' "
                f"AND order_date < DATE '{end_sql}'",
            ),
            (
                "sales.order_items",
                "SELECT count(*) FROM sales.order_items oi "
                "JOIN sales.orders o ON o.order_id = oi.order_id "
                f"WHERE o.order_date >= DATE '{start_sql}' "
                f"AND o.order_date < DATE '{end_sql}'",
            ),
            (
                "sales.returns",
                "SELECT count(*) FROM sales.returns "
                f"WHERE return_date >= DATE '{start_sql}' "
                f"AND return_date < DATE '{end_sql}'",
            ),
            (
                "web.page_events",
                "SELECT count(*) FROM web.page_events "
                f"WHERE event_date >= DATE '{start_sql}' "
                f"AND event_date < DATE '{end_sql}'",
            ),
        ]:
            try:
                count = conn.execute(sql).fetchone()[0]
            except Exception as exc:
                if label == "web.page_events":
                    print(f"skip verification {label}: {exc}")
                    continue
                raise
            print(f"verified {label} in {args.month}: {count} rows")


def main(argv=None) -> int:
    args = parse_args(argv)
    start, end = month_bounds(args.month)
    source_dir = args.source_dir or (
        Path(__file__).resolve().parents[1] / "source" / args.month
    )
    tables = load_source(source_dir, args.month)
    print(f"{args.month}: source={source_dir}")
    for (schema, table), data in tables.items():
        print(f"  {schema}.{table}: {data.num_rows} rows")
    if args.dry_run:
        print("dry run: validation complete, nothing loaded")
        return 0
    load_tables(args, tables)
    verify(args, start, end)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
