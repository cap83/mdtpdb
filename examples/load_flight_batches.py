"""Load multiple Arrow batches and compact the resulting small parquet files.

This is the pattern for incremental ingestion: send batches with
``mode="append"``, then run compaction once. A database must already exist.

    python examples/load_flight_batches.py \
        --uri grpc://127.0.0.1:8815 \
        --user admin --password secret --database demo \
        --batches 8 --rows-per-batch 50000
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa

from mdtpdb.protocols.flight_client import MdtpFlightClient


def batch(offset: int, rows: int) -> pa.Table:
    base = datetime(2026, 2, 1, tzinfo=timezone.utc)
    return pa.table(
        {
            "event_id": pa.array(range(offset, offset + rows), pa.int64()),
            "event_time": pa.array(
                [base + timedelta(seconds=i) for i in range(rows)],
                pa.timestamp("us", tz="UTC"),
            ),
            "kind": pa.array(
                [["click", "view", "buy"][i % 3] for i in range(rows)],
                pa.string(),
            ),
            "value": pa.array([float(i % 1000) for i in range(rows)], pa.float64()),
        }
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uri", default="grpc://127.0.0.1:8815")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--database", default="demo")
    parser.add_argument("--table", default="flight_events")
    parser.add_argument("--batches", type=int, default=8)
    parser.add_argument("--rows-per-batch", type=int, default=50_000)
    parser.add_argument("--tls-ca", type=Path)
    args = parser.parse_args()

    tls_root = args.tls_ca.read_bytes() if args.tls_ca else None
    client = MdtpFlightClient(args.uri, tls_root_certs=tls_root)
    client.login(user=args.user, password=args.password, database=args.database)
    try:
        for index in range(args.batches):
            result = client.put(
                batch(index * args.rows_per_batch, args.rows_per_batch),
                args.table,
                database=args.database,
                mode="overwrite" if index == 0 else "append",
            )
            print(
                f"batch {index + 1}/{args.batches}: "
                f"{result['rows']} rows, file={result['file']}"
            )

        compacted = client.compact(
            database=args.database,
            table=args.table,
            force=True,
        )
        print("compaction:", json.dumps(compacted, indent=2, default=str))

        totals = client.query(
            f"select count(*) as rows from {args.table}"
        )
        print("rows after compaction:", totals.to_pylist()[0]["rows"])
    finally:
        client.logout()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
