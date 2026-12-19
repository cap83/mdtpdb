#!/usr/bin/env python3
"""Integration probe: an active Flight query lease must protect old files."""

from __future__ import annotations

import json
import os
import time
import uuid

import psycopg
import pyarrow as pa

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient


def _dsn(port, database, password):
    return (
        f"postgresql://admin:{password}@127.0.0.1:{port}/{database}"
        "?sslmode=disable"
    )


def _table(rows, start):
    return pa.table(
        {
            "id": pa.array(range(start, start + rows), type=pa.int64()),
            "amount": pa.array([1.25] * rows, type=pa.float64()),
        }
    )


def main() -> None:
    password = "StressTest2026!"
    database = "lease_" + uuid.uuid4().hex[:8]
    with psycopg.connect(
        _dsn(5432, "main", password), autocommit=True
    ) as conn:
        conn.execute(f'CREATE DATABASE "{database}"')

    writer = MdtpFlightClient("grpc://127.0.0.1:8815")
    writer.login(user="admin", password=password, database=database)
    try:
        for index in range(10):
            writer.put(
                _table(200_000, index * 200_000),
                "lease_items",
                database=database,
                schema="public",
                mode="append",
            )
    finally:
        writer.logout()

    folder = f"/app/data/{database}/public/lease_items"
    files_before = sorted(name for name in os.listdir(folder) if name.endswith(".parquet"))

    reader = MdtpFlightClient("grpc://127.0.0.1:8815")
    reader.login(user="admin", password=password, database=database)
    stream = reader.query_reader(
        "SELECT id, amount FROM public.lease_items"
    )
    first_batch = stream.read_chunk()
    rows_before = first_batch.data.num_rows
    files_mid = sorted(name for name in os.listdir(folder) if name.endswith(".parquet"))

    with psycopg.connect(
        _dsn(5432, database, password), autocommit=True
    ) as conn:
        result = conn.execute(
            "DELETE FROM public.lease_items WHERE id < 1000 WAIT 20"
        ).fetchone()
        remaining = conn.execute(
            "SELECT count(*) FROM public.lease_items"
        ).fetchone()[0]

    files_after = sorted(name for name in os.listdir(folder) if name.endswith(".parquet"))
    rest = stream.read_all()
    reader.logout()

    report = {
        "database": database,
        "delete_result": result,
        "remaining_after_delete": int(remaining),
        "expected_remaining": 2_000_000 - 1000,
        "files_before": len(files_before),
        "files_mid": len(files_mid),
        "files_after_delete": len(files_after),
        "files_added_during_reader": sorted(set(files_after) - set(files_before)),
        "files_removed_during_reader": sorted(set(files_before) - set(files_after)),
        "first_batch_rows": rows_before,
        "rest_rows": rest.num_rows,
        "total_stream_rows": rows_before + rest.num_rows,
    }
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
