#!/usr/bin/env python3
"""Concurrent Flight ingestion into one managed table."""

from __future__ import annotations

import argparse
import json
import threading
import uuid

import psycopg
import pyarrow as pa

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient


def _dsn(port, database, password):
    return (
        f"postgresql://admin:{password}@127.0.0.1:{port}/{database}"
        "?sslmode=disable"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--flight-port", type=int, default=8815)
    parser.add_argument("--password", required=True)
    parser.add_argument("--writers", type=int, default=4)
    parser.add_argument("--batches-per-writer", type=int, default=5)
    parser.add_argument("--rows", type=int, default=100_000)
    args = parser.parse_args()

    database = "parallel_ingest_" + uuid.uuid4().hex[:8]
    with psycopg.connect(
        _dsn(args.port, "main", args.password), autocommit=True
    ) as conn:
        conn.execute(f'CREATE DATABASE "{database}"')
    with psycopg.connect(
        _dsn(args.port, database, args.password), autocommit=True
    ) as conn:
        conn.execute(
            "CREATE TABLE public.shared_events (id BIGINT, amount DOUBLE)"
        )

    errors: list[str] = []
    results: list[dict] = []
    lock = threading.Lock()

    def writer(index: int) -> None:
        try:
            client = MdtpFlightClient(
                f"grpc://127.0.0.1:{args.flight_port}"
            )
            client.login(
                user="admin",
                password=args.password,
                database=database,
            )
            try:
                for batch in range(args.batches_per_writer):
                    start = (index * args.batches_per_writer + batch) * args.rows
                    table = pa.table(
                        {
                            "id": pa.array(
                                range(start, start + args.rows),
                                type=pa.int64(),
                            ),
                            "amount": pa.array(
                                [1.5] * args.rows,
                                type=pa.float64(),
                            ),
                        }
                    )
                    client.put(
                        table,
                        "shared_events",
                        database=database,
                        schema="public",
                        mode="append",
                    )
                    with lock:
                        results.append(
                            {
                                "writer": index,
                                "batch": batch,
                                "rows": args.rows,
                            }
                        )
            finally:
                client.logout()
        except Exception as exc:
            with lock:
                errors.append(f"writer-{index}: {type(exc).__name__}: {exc}")

    threads = [
        threading.Thread(target=writer, args=(index,))
        for index in range(args.writers)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    with psycopg.connect(
        _dsn(args.port, database, args.password), autocommit=True
    ) as conn:
        actual_rows = conn.execute(
            "SELECT count(*) FROM public.shared_events"
        ).fetchone()[0]
        files = conn.execute(
            "SELECT count(*) FROM mdp.table_sizes "
            "WHERE table_name = 'shared_events'"
        ).fetchone()[0]

    print(
        json.dumps(
            {
                "database": database,
                "writers": args.writers,
                "batches_per_writer": args.batches_per_writer,
                "rows_per_batch": args.rows,
                "expected_rows": (
                    args.writers * args.batches_per_writer * args.rows
                ),
                "actual_rows": int(actual_rows),
                "completed_batches": len(results),
                "errors": errors,
                "table_size_rows": int(files),
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
