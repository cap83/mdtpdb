#!/usr/bin/env python3
"""Deterministic Arrow Flight ingestion benchmark.

Runs inside the server container (localhost Flight/PG) so network and client
CPU are identical for stable and new builds. The script creates a throwaway
database, optionally a partitioned table, uploads identical Arrow batches and
prints a JSON report.
"""

from __future__ import annotations

import argparse
import datetime
import json
import time
import uuid

import psycopg
import pyarrow as pa

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient


def _pg_dsn(
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
) -> str:
    return (
        f"postgresql://{user}:{password}@{host}:{port}/{database}"
        "?sslmode=disable"
    )


def _table(rows: int, start: int, partitioned: bool) -> pa.Table:
    ids = pa.array(range(start, start + rows), type=pa.int64())
    amounts = pa.array([1.25] * rows, type=pa.float64())
    if partitioned:
        base = datetime.date(2026, 1, 10)
        dates = pa.array([base] * rows, type=pa.date32())
        return pa.table(
            {
                "event_date": dates,
                "id": ids,
                "amount": amounts,
            }
        )
    return pa.table({"id": ids, "amount": amounts})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--pg-port", type=int, default=5432)
    parser.add_argument("--flight-port", type=int, default=8815)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", required=True)
    parser.add_argument("--rows-per-batch", type=int, default=1_000_000)
    parser.add_argument("--batches", type=int, default=8)
    parser.add_argument("--partitioned", action="store_true")
    parser.add_argument(
        "--stream-compression",
        choices=("none", "lz4", "zstd"),
        default="none",
        help="Arrow Flight IPC stream compression for put()",
    )
    parser.add_argument("--table", default="events")
    parser.add_argument("--database-prefix", default="bench_ingest")
    args = parser.parse_args()

    database = f"{args.database_prefix}_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(
        _pg_dsn(
            args.host,
            args.pg_port,
            "main",
            args.user,
            args.password,
        ),
        connect_timeout=20,
        autocommit=True,
    ) as conn:
        conn.execute(f'CREATE DATABASE "{database}"')
    with psycopg.connect(
        _pg_dsn(
            args.host,
            args.pg_port,
            database,
            args.user,
            args.password,
        ),
        connect_timeout=20,
        autocommit=True,
    ) as conn:
        if args.partitioned:
            conn.execute(
                f'CREATE TABLE public."{args.table}" '
                "(event_date DATE, id BIGINT, amount DOUBLE) "
                "PARTITION BY RANGE (event_date)"
            )
            conn.execute(
                f'ALTER TABLE public."{args.table}" '
                "SET PARTITION INTERVAL '1 month'"
            )

    client = MdtpFlightClient(f"grpc://{args.host}:{args.flight_port}")
    batches = []
    total_rows = 0
    total_bytes = 0
    total_seconds = 0.0
    try:
        client.login(
            user=args.user,
            password=args.password,
            database=database,
        )
        start_row = 0
        for index in range(args.batches):
            table = _table(
                args.rows_per_batch,
                start_row,
                args.partitioned,
            )
            started = time.perf_counter()
            result = client.put(
                table,
                args.table,
                database=database,
                schema="public",
                mode="append",
                compression=(
                    None
                    if args.stream_compression == "none"
                    else args.stream_compression
                ),
            )
            elapsed = time.perf_counter() - started
            sizes = table.nbytes
            batches.append(
                {
                    "index": index,
                    "rows": table.num_rows,
                    "bytes": sizes,
                    "seconds": round(elapsed, 6),
                    "result_rows": result.get("rows"),
                    "result_bytes": result.get("bytes"),
                    "mode": result.get("mode"),
                }
            )
            total_rows += table.num_rows
            total_bytes += sizes
            total_seconds += elapsed
            start_row += args.rows_per_batch
    finally:
        client.logout()

    with psycopg.connect(
        _pg_dsn(
            args.host,
            args.pg_port,
            database,
            args.user,
            args.password,
        ),
        connect_timeout=20,
        autocommit=True,
    ) as conn:
        actual_rows = conn.execute(
            f'SELECT count(*) FROM public."{args.table}"'
        ).fetchone()[0]

    report = {
        "database": database,
        "host": args.host,
        "stream_compression": args.stream_compression,
        "table": args.table,
        "partitioned": bool(args.partitioned),
        "rows_per_batch": args.rows_per_batch,
        "batches": args.batches,
        "total_rows": total_rows,
        "actual_rows": int(actual_rows),
        "total_bytes": total_bytes,
        "total_seconds": round(total_seconds, 6),
        "rows_per_second": round(total_rows / total_seconds, 2)
        if total_seconds
        else None,
        "mib_per_second": round(
            (total_bytes / (1024 * 1024)) / total_seconds,
            3,
        )
        if total_seconds
        else None,
        "batch_results": batches,
    }
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
