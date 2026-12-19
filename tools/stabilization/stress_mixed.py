#!/usr/bin/env python3
"""Mixed read/write/ingest/compaction workload for the stabilization branch."""

from __future__ import annotations

import argparse
import datetime
import json
import threading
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


def _table(rows: int, start: int, include_grp: bool = True) -> pa.Table:
    ids = pa.array(range(start, start + rows), type=pa.int64())
    amounts = pa.array([1.25] * rows, type=pa.float64())
    if include_grp:
        groups = pa.array([index % 10 for index in range(rows)], type=pa.int64())
        return pa.table({"id": ids, "grp": groups, "amount": amounts})
    return pa.table({"id": ids, "amount": amounts})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--flight-port", type=int, default=8815)
    parser.add_argument("--password", required=True)
    parser.add_argument("--duration", type=float, default=60.0)
    parser.add_argument("--seed-batches", type=int, default=10)
    parser.add_argument("--seed-rows", type=int, default=100_000)
    parser.add_argument("--ingest-batches", type=int, default=20)
    parser.add_argument("--ingest-rows", type=int, default=100_000)
    args = parser.parse_args()

    database = "stress_" + uuid.uuid4().hex[:8]
    with psycopg.connect(
        _dsn(args.port, "main", args.password),
        connect_timeout=20,
        autocommit=True,
    ) as conn:
        conn.execute(f'CREATE DATABASE "{database}"')

    clients = []
    errors: list[str] = []
    counts = {
        "seed_batches": 0,
        "reader_queries": 0,
        "dml_ops": 0,
        "ingest_batches": 0,
        "compactions": 0,
        "admin_queries": 0,
    }
    lock = threading.Lock()
    stop = threading.Event()

    def record_error(prefix, exc):
        with lock:
            errors.append(f"{prefix}: {type(exc).__name__}: {exc}")

    def new_client():
        client = MdtpFlightClient(f"grpc://127.0.0.1:{args.flight_port}")
        client.login(user="admin", password=args.password, database=database)
        with lock:
            clients.append(client)
        return client

    # Seed a managed table with multiple small files through the Flight path.
    seed_client = new_client()
    try:
        for index in range(args.seed_batches):
            seed_client.put(
                _table(args.seed_rows, index * args.seed_rows),
                "items",
                database=database,
                schema="public",
                mode="append",
            )
            with lock:
                counts["seed_batches"] += 1
    finally:
        seed_client.logout()

    def reader(worker: int):
        try:
            with psycopg.connect(
                _dsn(args.port, database, args.password),
                connect_timeout=20,
                autocommit=True,
            ) as conn:
                while not stop.is_set():
                    grp = (worker + counts["reader_queries"]) % 10
                    conn.execute(
                        "SELECT count(*) FROM public.items "
                        f"WHERE grp = {int(grp)}"
                    ).fetchone()
                    with lock:
                        counts["reader_queries"] += 1
        except Exception as exc:
            record_error(f"reader-{worker}", exc)

    def dml_writer():
        sequence = 0
        probe_base = 1_000_000_000
        try:
            with psycopg.connect(
                _dsn(args.port, database, args.password),
                connect_timeout=20,
                autocommit=True,
            ) as conn:
                while not stop.is_set():
                    key = probe_base + sequence
                    grp = sequence % 10
                    conn.execute(
                        "INSERT INTO public.items "
                        f"VALUES ({key}, {grp}, 1.0) WAIT 5"
                    )
                    conn.execute(
                        "UPDATE public.items SET amount = amount + 1 "
                        f"WHERE id = {key} WAIT 5"
                    )
                    conn.execute(
                        f"DELETE FROM public.items WHERE id = {key} WAIT 5"
                    )
                    sequence += 1
                    with lock:
                        counts["dml_ops"] += 3
                    time.sleep(0.02)
        except Exception as exc:
            record_error("dml-writer", exc)

    def ingester():
        try:
            client = new_client()
            try:
                for index in range(args.ingest_batches):
                    if stop.is_set():
                        break
                    client.put(
                        _table(args.ingest_rows, index * args.ingest_rows, False),
                        "stream_items",
                        database=database,
                        schema="public",
                        mode="append",
                    )
                    with lock:
                        counts["ingest_batches"] += 1
                    time.sleep(0.02)
            finally:
                client.logout()
        except Exception as exc:
            record_error("ingester", exc)

    def compactor():
        try:
            client = new_client()
            try:
                while not stop.is_set():
                    client.compact(
                        database=database,
                        schema="public",
                        table="items",
                        force=True,
                    )
                    with lock:
                        counts["compactions"] += 1
                    time.sleep(1.0)
            finally:
                client.logout()
        except Exception as exc:
            record_error("compactor", exc)

    def admin_probe():
        try:
            with psycopg.connect(
                _dsn(args.port, database, args.password),
                connect_timeout=20,
                autocommit=True,
            ) as conn:
                while not stop.is_set():
                    conn.execute("SELECT * FROM mdp.dml_wal").fetchall()
                    conn.execute("SELECT * FROM mdp.dml_queue LIMIT 5").fetchall()
                    with lock:
                        counts["admin_queries"] += 2
                    time.sleep(0.5)
        except Exception as exc:
            record_error("admin", exc)

    threads = [
        threading.Thread(target=reader, args=(index,), name=f"reader-{index}")
        for index in range(3)
    ]
    threads.append(threading.Thread(target=dml_writer, name="dml-writer"))
    threads.append(threading.Thread(target=ingester, name="ingester"))
    threads.append(threading.Thread(target=compactor, name="compactor"))
    threads.append(threading.Thread(target=admin_probe, name="admin"))
    for thread in threads:
        thread.start()
    time.sleep(args.duration)
    stop.set()
    for thread in threads:
        thread.join(timeout=30)

    # Remove any probe rows left by a stop between INSERT and DELETE.
    try:
        with psycopg.connect(
            _dsn(args.port, database, args.password),
            connect_timeout=20,
            autocommit=True,
        ) as conn:
            conn.execute(
                "DELETE FROM public.items WHERE id >= 1000000000 WAIT 10"
            )
            item_rows = conn.execute(
                "SELECT count(*) FROM public.items"
            ).fetchone()[0]
            stream_rows = conn.execute(
                "SELECT count(*) FROM public.stream_items"
            ).fetchone()[0]
            dml_queue = conn.execute(
                "SELECT count(*) FROM mdp.dml_queue "
                "WHERE status IN ('queued', 'running')"
            ).fetchone()[0]
    except Exception as exc:
        record_error("cleanup", exc)
        item_rows = None
        stream_rows = None
        dml_queue = None

    report = {
        "database": database,
        "duration_seconds": args.duration,
        "counts": counts,
        "errors": errors,
        "item_rows": item_rows,
        "expected_item_rows": args.seed_batches * args.seed_rows,
        "stream_rows": stream_rows,
        "expected_stream_rows": args.ingest_batches * args.ingest_rows,
        "pending_dml": dml_queue,
    }
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
