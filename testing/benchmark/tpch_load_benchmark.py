"""Load TPC-H SF10 tables into MDTPDB through Arrow Flight.

This tool measures the Flight write path only. The target database must exist;
tables are created by the first ``put`` and subsequent batches append to them.
Schema creation is therefore also performed by Flight from the Arrow batches.

Example:

    python testing/benchmark/tpch_load_benchmark.py --host 127.0.0.1 \
        --flight-port 58850 --user admin --password secret \
        --database bench_tpch_flight_500k \
        --source-duckdb /tmp/tpch-sf10.db --batch-rows 500000 \
        --json-out tpch-load-500k.json
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone

import duckdb
import pyarrow as pa

from mdtpdb_client import MdtpFlightClient

TPCH_TABLES = (
    "nation",
    "region",
    "part",
    "supplier",
    "partsupp",
    "customer",
    "orders",
    "lineitem",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--flight-port", type=int, default=8815)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument(
        "--source-duckdb", default="/tmp/tpch-sf10.db"
    )
    parser.add_argument("--batch-rows", type=int, default=1_000_000)
    parser.add_argument("--json-out")
    args = parser.parse_args()
    if args.batch_rows < 1:
        parser.error("--batch-rows must be positive")

    source = duckdb.connect(args.source_duckdb, read_only=True)
    client = MdtpFlightClient(f"grpc://{args.host}:{args.flight_port}")
    tables = []
    total_rows = 0
    total_batches = 0
    total_started = time.perf_counter()
    try:
        client.login(
            user=args.user,
            password=args.password,
            database=args.database,
        )
        for name in TPCH_TABLES:
            reader = source.sql(
                f"SELECT * FROM {name}"
            ).to_arrow_reader(args.batch_rows)
            table_started = time.perf_counter()
            rows = 0
            batches = 0
            for batch in reader:
                if batch.num_rows == 0:
                    continue
                result = client.put(
                    pa.Table.from_batches([batch]),
                    name,
                    database=args.database,
                    mode="append",
                )
                rows += batch.num_rows
                batches += 1
            tables.append(
                {
                    "table": name,
                    "rows": rows,
                    "batches": batches,
                    "seconds": time.perf_counter() - table_started,
                }
            )
            total_rows += rows
            total_batches += batches
            print(
                f"{name}: {rows} rows in {batches} batches "
                f"({time.perf_counter() - table_started:.2f} s)",
                flush=True,
            )
    finally:
        source.close()
        client.logout()

    total_seconds = time.perf_counter() - total_started
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "host": args.host,
        "flight_port": args.flight_port,
        "database": args.database,
        "source_duckdb": args.source_duckdb,
        "batch_rows": args.batch_rows,
        "rows": total_rows,
        "batches": total_batches,
        "seconds": total_seconds,
        "rows_per_second": total_rows / total_seconds if total_seconds else None,
        "tables": tables,
        "protocol": "Arrow Flight do_put",
    }
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
    print(
        f"total: {total_rows} rows in {total_batches} batches, "
        f"{total_seconds:.2f} s ({result['rows_per_second']:.0f} rows/s)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
