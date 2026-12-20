# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Load one closed month with stage -> transform/dedup -> swap.

The CSV source is loaded into the ``staging`` raw tables with load metadata.
SQL then deduplicates the raw rows, joins the Kimball dimensions and writes
unpartitioned clean fact buffers.  After validation, each clean buffer replaces
its monthly partition with ``EXCHANGE`` (existing non-empty partition) or
``ATTACH`` (new partition).  The staging/clean buffers are normally truncated
after a successful swap.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pyarrow as pa

from mdtpdb_client import MdtpFlightClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kimball_sql import (
    CLEAN_TABLES,
    FACT_KEYS,
    fact_events_sql,
    fact_returns_sql,
    fact_sales_sql,
)
from roastduckstore_data import add_load_metadata

MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
TYPE_MAP = {
    "int64": pa.int64(),
    "int32": pa.int32(),
    "float64": pa.float64(),
    "str": pa.string(),
    "date": pa.date32(),
    "timestamp": pa.timestamp("us"),
}

# table name -> (CSV file, ordered columns)
SOURCE_TABLES = {
    "orders": (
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
    "order_items": (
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
    "returns": (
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
    "page_events": (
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
SOURCE_KEYS = {
    "orders": ("order_id",),
    "order_items": ("order_id", "line_no"),
    "returns": ("return_id",),
    "page_events": ("event_id",),
}
FACT_PARTITION_COLUMNS = {
    "fact_sales": "order_date",
    "fact_returns": "return_date",
    "fact_page_events": "event_date",
}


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
    parser.add_argument("--database", default="roastduckstore")
    parser.add_argument("--tls-ca", type=Path)
    parser.add_argument(
        "--mode",
        choices=("merge", "replace"),
        default="merge",
        help=(
            "merge: combine an existing target month with the new source "
            "(default, preserves late-arriving rows); replace: source must be "
            "a complete monthly snapshot"
        ),
    )
    parser.add_argument(
        "--reset-month",
        action="store_true",
        help="drop the target month partitions and stage/clean tables first",
    )
    parser.add_argument(
        "--keep-stage",
        action="store_true",
        help="do not truncate staging/clean tables after a successful swap",
    )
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
    end = date(
        year + (month_number == 12),
        1 if month_number == 12 else month_number + 1,
        1,
    )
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


def load_source(source_dir: Path, month: str) -> dict[str, pa.Table]:
    start, end = month_bounds(month)
    missing = [
        name for name in REQUIRED_FILES if not (source_dir / name).is_file()
    ]
    if missing:
        raise SystemExit(
            f"missing required source files in {source_dir}: {', '.join(sorted(missing))}"
        )
    tables: dict[str, pa.Table] = {}
    for table, (filename, columns) in SOURCE_TABLES.items():
        path = source_dir / filename
        if not path.is_file():
            continue
        data = read_csv_table(path, columns)
        if table in ("orders", "returns", "page_events"):
            date_column = {
                "orders": "order_date",
                "returns": "return_date",
                "page_events": "event_date",
            }[table]
            bad = [
                value for value in data[date_column].to_pylist()
                if not (start <= value < end)
            ]
            if bad:
                raise SystemExit(
                    f"{filename}: {date_column} outside {month}: {bad[0]}"
                )
        tables[table] = data
    return tables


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


def _table_exists(conn, schema: str, table: str) -> bool:
    return bool(
        conn.execute(
            "SELECT count(*) FROM information_schema.tables "
            f"WHERE table_schema = '{schema}' AND table_name = '{table}'"
        ).fetchone()[0]
    )


def _preflight(args, tables: dict[str, pa.Table]) -> None:
    with _connect(args) as conn:
        for table in tables:
            if not _table_exists(conn, "staging", table):
                raise SystemExit(
                    f"staging.{table} does not exist; run load_demo.py first"
                )
        if "page_events" in tables:
            if not _table_exists(conn, "dwh", "fact_page_events"):
                raise SystemExit(
                    "web source supplied but dwh web dimensions/fact are "
                    "missing; bootstrap with --with-web-events"
                )


def _truncate_stage(conn, source_tables: list[str]) -> None:
    for table in source_tables:
        if _table_exists(conn, "staging", table):
            conn.execute(f"TRUNCATE TABLE staging.{table}")


def _partitions(conn, table: str, database: str) -> set[str]:
    escaped_database = database.replace("'", "''")
    rows = conn.execute(
        "SELECT partition_name FROM mdp.table_partitions "
        f"WHERE database_name = '{escaped_database}' "
        f"AND table_name = '{table}' AND state = 'active'"
    ).fetchall()
    return {row[0] for row in rows}


def _reset_month(conn, start: date, end: date, database: str) -> None:
    partition = f"p{start.year:04d}_{start.month:02d}"
    for table in ("fact_sales", "fact_returns", "fact_page_events"):
        if not _table_exists(conn, "dwh", table):
            continue
        if partition in _partitions(conn, table, database):
            conn.execute(
                f"ALTER TABLE dwh.{table} DROP PARTITION {partition}"
            )
            print(f"reset: dropped dwh.{table}.{partition}")
    for table in ("fact_sales", "fact_returns", "fact_page_events"):
        conn.execute(f"DROP TABLE IF EXISTS staging.{table}_clean")


def _duplicate_counts(tables: dict[str, pa.Table]) -> dict[str, int]:
    result = {}
    for table, data in tables.items():
        keys = SOURCE_KEYS[table]
        seen = set()
        duplicates = 0
        columns = [data[key].to_pylist() for key in keys]
        for row in zip(*columns):
            if row in seen:
                duplicates += 1
            else:
                seen.add(row)
        result[table] = duplicates
    return result


def _load_stage(
    args,
    tables: dict[str, pa.Table],
    *,
    load_id: str,
) -> None:
    loaded_at = datetime.now()
    with _connect(args) as conn:
        _truncate_stage(conn, list(SOURCE_TABLES))
    tls_root = args.tls_ca.read_bytes() if args.tls_ca else None
    with MdtpFlightClient(args.flight_uri, tls_root_certs=tls_root) as client:
        health = client.health()
        print(f"server version={health['version']} sessions={health['sessions']}")
        client.login(
            user=args.user,
            password=args.password,
            database=args.database,
        )
        for table, data in tables.items():
            staged = add_load_metadata(
                data,
                load_id=load_id,
                load_seq=1,
                loaded_at=loaded_at,
            )
            result = client.put(
                staged,
                table,
                database=args.database,
                schema="staging",
                mode="overwrite",
            )
            print(
                f"staged staging.{table}: "
                f"{result.get('rows', staged.num_rows)} rows "
                f"(duplicates in batch: {_duplicate_counts({table: data})[table]})"
            )


def _validate_fact(conn, fact: str, start: date, end: date) -> None:
    clean = CLEAN_TABLES[fact]
    keys = ", ".join(FACT_KEYS[fact])
    date_column = FACT_PARTITION_COLUMNS[fact]
    start_sql = start.isoformat()
    end_sql = end.isoformat()
    checks = {
        "duplicate grain": (
            f"SELECT count(*) FROM (SELECT {keys} FROM {clean} "
            f"GROUP BY {keys} HAVING count(*) > 1)"
        ),
        "null partition date": (
            f"SELECT count(*) FROM {clean} WHERE {date_column} IS NULL"
        ),
        "rows outside month": (
            f"SELECT count(*) FROM {clean} "
            f"WHERE {date_column} < DATE '{start_sql}' "
            f"OR {date_column} >= DATE '{end_sql}'"
        ),
    }
    if fact == "fact_sales":
        checks["unknown dimensions"] = (
            f"SELECT count(*) FROM {clean} "
            "WHERE customer_sk = 0 OR product_sk = 0 OR channel_sk = 0"
        )
        checks["invalid measures"] = (
            f"SELECT count(*) FROM {clean} "
            "WHERE quantity <= 0 OR net_revenue < 0"
        )
    elif fact == "fact_returns":
        checks["unknown dimensions"] = (
            f"SELECT count(*) FROM {clean} "
            "WHERE customer_sk = 0 OR product_sk = 0 OR reason_sk = 0"
        )
        checks["invalid measures"] = (
            f"SELECT count(*) FROM {clean} "
            "WHERE quantity <= 0 OR refund_amount < 0"
        )
    else:
        checks["unknown dimensions"] = (
            f"SELECT count(*) FROM {clean} "
            "WHERE event_type_sk = 0 OR device_sk = 0 OR page_sk = 0 "
            "OR referrer_sk = 0 OR country_sk = 0"
        )

    failed = []
    for label, sql in checks.items():
        count = conn.execute(sql).fetchone()[0]
        if count:
            failed.append(f"{fact}: {label} = {count}")
    if failed:
        raise SystemExit("validation failed:\n  " + "\n  ".join(failed))


def _fact_counts(conn, fact: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {CLEAN_TABLES[fact]}").fetchone()[0]


def _transform(
    conn, args, start: date, end: date, available: set[str]
) -> tuple[list[str], dict[str, int]]:
    facts = []
    counts = {}
    builders = [("fact_sales", fact_sales_sql)]
    if "returns" in available:
        builders.append(("fact_returns", fact_returns_sql))
    if "page_events" in available:
        builders.append(("fact_page_events", fact_events_sql))
    for fact, builder in builders:
        sql = builder(start, end, args.mode)
        conn.execute(sql)
        count = _fact_counts(conn, fact)
        print(f"clean {CLEAN_TABLES[fact]}: {count} rows (mode={args.mode})")
        _validate_fact(conn, fact, start, end)
        facts.append(fact)
        counts[fact] = count
    return facts, counts


def _swap(
    conn, facts: list[str], start: date, end: date, database: str
) -> None:
    partition = f"p{start.year:04d}_{start.month:02d}"
    start_sql = start.isoformat()
    end_sql = end.isoformat()
    for fact in facts:
        if partition in _partitions(conn, fact, database):
            conn.execute(
                f"ALTER TABLE dwh.{fact} EXCHANGE PARTITION {partition} "
                f"WITH TABLE {CLEAN_TABLES[fact]}"
            )
            action = "EXCHANGE"
        else:
            conn.execute(
                f"ALTER TABLE dwh.{fact} ATTACH PARTITION {partition} "
                f"FOR VALUES FROM ('{start_sql}') TO ('{end_sql}') "
                f"FROM TABLE {CLEAN_TABLES[fact]}"
            )
            action = "ATTACH"
        print(f"swapped dwh.{fact}.{partition} via {action}")
        count = conn.execute(
            f"SELECT count(*) FROM dwh.{fact} "
            f"WHERE {FACT_PARTITION_COLUMNS[fact]} >= DATE '{start_sql}' "
            f"AND {FACT_PARTITION_COLUMNS[fact]} < DATE '{end_sql}'"
        ).fetchone()[0]
        print(f"target dwh.{fact} in {start:%Y-%m}: {count} rows")


def _sql_text(value: str | None) -> str:
    if value is None:
        return "NULL"
    return "'" + value.replace("'", "''") + "'"


def _record_run(
    conn,
    *,
    month: str,
    mode: str,
    load_id: str,
    started_at: datetime,
    finished_at: datetime,
    source_rows: int,
    clean_rows: int,
    duplicates_removed: int,
) -> None:
    if not _table_exists(conn, "etl", "load_runs"):
        print("etl.load_runs not present; run was not recorded")
        return
    sql = (
        "INSERT INTO etl.load_runs VALUES ("
        f"{_sql_text('run-' + uuid4().hex[:12])}, "
        f"{_sql_text(month)}, {_sql_text(mode)}, {_sql_text(load_id)}, "
        f"{_sql_text('succeeded')}, "
        f"TIMESTAMP '{started_at.isoformat(sep=' ', timespec='microseconds')}', "
        f"TIMESTAMP '{finished_at.isoformat(sep=' ', timespec='microseconds')}', "
        f"{int(source_rows)}, {int(clean_rows)}, "
        f"{int(duplicates_removed)}, NULL) WAIT 30"
    )
    try:
        result = conn.execute(sql).fetchone()
    except psycopg.Error as exc:
        print(f"warning: could not record etl.load_runs: {exc}")
        return
    print(f"ledger etl.load_runs: {result[0] if result else 'recorded'}")


def _cleanup(conn, facts: list[str], *, keep_stage: bool) -> None:
    if keep_stage:
        print("keeping staging/clean tables (--keep-stage)")
        return
    for fact in facts:
        conn.execute(f"TRUNCATE TABLE {CLEAN_TABLES[fact]}")
    _truncate_stage(conn, list(SOURCE_TABLES))
    print("truncated staging/clean buffers")


def main(argv=None) -> int:
    args = parse_args(argv)
    start, end = month_bounds(args.month)
    source_dir = args.source_dir or (
        Path(__file__).resolve().parents[1] / "source" / args.month
    )
    tables = load_source(source_dir, args.month)
    print(f"{args.month}: source={source_dir}")
    duplicate_map = _duplicate_counts(tables)
    for table, data in tables.items():
        print(
            f"  {table}: {data.num_rows} rows, "
            f"duplicate-key rows {duplicate_map[table]}"
        )
    if args.dry_run:
        print("dry run: validation complete, nothing loaded")
        return 0

    load_id = f"etl-{args.month}-{uuid4().hex[:8]}"
    print(f"load_id={load_id} mode={args.mode}")
    _preflight(args, tables)
    if args.reset_month:
        with _connect(args) as conn:
            _reset_month(conn, start, end, args.database)
    _load_stage(args, tables, load_id=load_id)
    started_at = datetime.now()
    source_rows = sum(data.num_rows for data in tables.values())

    with _connect(args) as conn:
        facts, clean_counts = _transform(conn, args, start, end, set(tables))
        _swap(conn, facts, start, end, args.database)
        finished_at = datetime.now()
        _record_run(
            conn,
            month=args.month,
            mode=args.mode,
            load_id=load_id,
            started_at=started_at,
            finished_at=finished_at,
            source_rows=source_rows,
            clean_rows=sum(clean_counts.values()),
            duplicates_removed=sum(duplicate_map.values()),
        )
        _cleanup(conn, facts, keep_stage=args.keep_stage)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
