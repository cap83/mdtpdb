#!/usr/bin/env python3
"""Wait for the Kafka load-test table to reach the target row count."""

import argparse
import datetime
import time

import psycopg
from psycopg import sql


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", required=True, help="PostgreSQL connection string")
    parser.add_argument("--schema", default="public")
    parser.add_argument("--table", default="perf_orders")
    parser.add_argument("--target-rows", type=int, default=10_000_000)
    parser.add_argument(
        "--produce-start-ms",
        type=int,
        help="producer start timestamp printed by produce.sh",
    )
    parser.add_argument(
        "--produce-end-ms",
        type=int,
        help="producer end timestamp printed by produce.sh",
    )
    parser.add_argument("--interval-seconds", type=float, default=2.0)
    parser.add_argument("--timeout-seconds", type=float, default=300.0)
    args = parser.parse_args()

    query = sql.SQL("select count(*) from {}.{}").format(
        sql.Identifier(args.schema),
        sql.Identifier(args.table),
    )
    started = time.time()
    with psycopg.connect(args.dsn, connect_timeout=10, autocommit=True) as conn:
        while True:
            rows = conn.execute(query).fetchone()[0]
            now_ms = int(time.time() * 1000)
            tail = ""
            total = ""
            if args.produce_end_ms is not None:
                tail = (
                    f" tail={round((now_ms - args.produce_end_ms) / 1000, 3)}s"
                )
            if args.produce_start_ms is not None:
                total = (
                    f" total={round((now_ms - args.produce_start_ms) / 1000, 3)}s"
                )
            print(
                f"{datetime.datetime.now().strftime('%H:%M:%S')}"
                f" rows={rows}{tail}{total}",
                flush=True,
            )
            if rows >= args.target_rows:
                print(f"LOAD_END_MS={now_ms}")
                if args.produce_end_ms is not None:
                    print(
                        "TAIL_SECONDS="
                        f"{(now_ms - args.produce_end_ms) / 1000:.3f}"
                    )
                if args.produce_start_ms is not None:
                    print(
                        "TOTAL_FROM_PRODUCE_START_SECONDS="
                        f"{(now_ms - args.produce_start_ms) / 1000:.3f}"
                    )
                return
            if time.time() - started > args.timeout_seconds:
                raise SystemExit(
                    f"Timed out waiting for {args.target_rows} rows; last count {rows}"
                )
            time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
