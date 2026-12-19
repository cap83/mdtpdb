#!/usr/bin/env python3
"""Deterministic smoke performance gate for a running MDTPDB server.

The gate is intentionally broad: it catches order-of-magnitude regressions and
compression-policy regressions, not small run-to-run noise. Run it against a
fresh server (for example inside the CI Docker container).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
from pathlib import Path

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient


def _pg_dsn(args, database: str) -> str:
    return (
        f"postgresql://{args.user}:{args.password}@"
        f"{args.host}:{args.pg_port}/{database}?sslmode=disable"
    )


def _batch(rows: int, start: int) -> pa.Table:
    ids = pa.array(range(start, start + rows), type=pa.int64())
    user_ids = pa.array(
        [index % 1000 for index in range(start, start + rows)],
        type=pa.int64(),
    )
    amounts = pa.array([1.5] * rows, type=pa.float64())
    return pa.table(
        {"id": ids, "user_id": user_ids, "amount": amounts}
    )


def _query_once(conn, sql: str) -> tuple[float, list]:
    started = time.perf_counter()
    with conn.cursor() as cursor:
        cursor.execute(sql)
        rows = cursor.fetchall()
    return time.perf_counter() - started, rows


def _check_compression(location: str, expected: str, rows: int) -> dict:
    files = sorted(Path(location).rglob("*.parquet"))
    if not files:
        raise RuntimeError(f"no parquet files under {location}")
    actual = {
        pq.read_metadata(path).row_group(0).column(0).compression
        for path in files
    }
    wanted = {
        "snappy": "SNAPPY",
        "zstd": "ZSTD",
        "none": "UNCOMPRESSED",
    }[expected]
    if actual != {wanted}:
        raise RuntimeError(
            f"expected parquet compression {wanted}, found {sorted(actual)}"
        )
    total_bytes = sum(path.stat().st_size for path in files)
    return {
        "files": len(files),
        "compression": sorted(actual),
        "total_bytes": total_bytes,
        "bytes_per_row": round(total_bytes / rows, 3) if rows else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--pg-port", type=int, default=5432)
    parser.add_argument("--flight-port", type=int, default=8815)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", required=True)
    parser.add_argument("--rows", type=int, default=500_000)
    parser.add_argument("--batch-rows", type=int, default=100_000)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument(
        "--expected-compression",
        choices=("snappy", "zstd", "none"),
        default="snappy",
    )
    parser.add_argument(
        "--stream-compression",
        choices=("none", "lz4", "zstd"),
        default="none",
        help="Arrow Flight IPC stream compression for put()",
    )
    parser.add_argument(
        "--min-ingest-rows-per-second",
        type=float,
        default=50_000.0,
    )
    parser.add_argument(
        "--max-query-seconds",
        type=float,
        default=5.0,
    )
    args = parser.parse_args()
    if args.rows < 1 or args.batch_rows < 1:
        parser.error("--rows and --batch-rows must be positive")

    database = "perf_gate_" + uuid.uuid4().hex[:8]
    with psycopg.connect(
        _pg_dsn(args, "main"),
        connect_timeout=20,
        autocommit=True,
    ) as admin:
        admin.execute(f'CREATE DATABASE "{database}"')

    client = MdtpFlightClient(f"grpc://{args.host}:{args.flight_port}")
    login_started = time.perf_counter()
    try:
        client.login(
            user=args.user,
            password=args.password,
            database=database,
        )
        login_seconds = time.perf_counter() - login_started
        loaded = 0
        ingest_started = time.perf_counter()
        while loaded < args.rows:
            count = min(args.batch_rows, args.rows - loaded)
            client.put(
                _batch(count, loaded),
                "perf_items",
                database=database,
                schema="public",
                mode="append",
                compression=(
                    None
                    if args.stream_compression == "none"
                    else args.stream_compression
                ),
            )
            loaded += count
        ingest_seconds = time.perf_counter() - ingest_started
    finally:
        client.logout()

    with psycopg.connect(
        _pg_dsn(args, database),
        connect_timeout=20,
        autocommit=True,
    ) as conn:
        conn.execute("SELECT 1").fetchall()
        actual_rows = conn.execute(
            "SELECT count(*) FROM public.perf_items"
        ).fetchone()[0]
        if actual_rows != args.rows:
            raise RuntimeError(
                f"ingest row count mismatch: {actual_rows} != {args.rows}"
            )

        queries = {
            "count": "SELECT count(*) FROM public.perf_items",
            "filtered": (
                "SELECT count(*) FROM public.perf_items "
                "WHERE user_id < 10"
            ),
            "aggregate": "SELECT sum(amount) FROM public.perf_items",
        }
        query_seconds: dict[str, float] = {}
        for name, sql in queries.items():
            _query_once(conn, sql)
            samples = []
            for _ in range(args.repeats):
                elapsed, _ = _query_once(conn, sql)
                samples.append(elapsed)
            query_seconds[name] = statistics.median(samples)

        location = conn.execute(
            "SELECT location FROM mdp.table_sizes "
            "WHERE table_name = 'perf_items'"
        ).fetchone()
        if location is None:
            raise RuntimeError("cannot resolve perf_items location")

    ingest_rate = args.rows / ingest_seconds if ingest_seconds else 0.0
    compression_check = _check_compression(
        str(location[0]),
        args.expected_compression,
        args.rows,
    )

    failures = []
    if ingest_rate < args.min_ingest_rows_per_second:
        failures.append(
            f"ingest {ingest_rate:.0f} rows/s < "
            f"{args.min_ingest_rows_per_second:.0f} rows/s"
        )
    for name, elapsed in query_seconds.items():
        if elapsed > args.max_query_seconds:
            failures.append(
                f"{name} query {elapsed:.3f}s > "
                f"{args.max_query_seconds:.3f}s"
            )

    report = {
        "passed": not failures,
        "database": database,
        "rows": args.rows,
        "stream_compression": args.stream_compression,
        "login_seconds": round(login_seconds, 4),
        "ingest_seconds": round(ingest_seconds, 4),
        "ingest_rows_per_second": round(ingest_rate, 2),
        "query_seconds": {
            name: round(value, 4)
            for name, value in query_seconds.items()
        },
        "compression": compression_check,
        "thresholds": {
            "min_ingest_rows_per_second": args.min_ingest_rows_per_second,
            "max_query_seconds": args.max_query_seconds,
        },
        "failures": failures,
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
