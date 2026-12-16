"""Load an Arrow table into MDTPDB over Arrow Flight.

The database must already exist: Flight does not execute catalog DDL. Create it
once over PostgreSQL (``CREATE DATABASE demo``), then run this script.

    python examples/load_flight.py --uri grpc://127.0.0.1:8815 \
        --user admin --password secret --database demo --rows 100000

Use ``--mode append`` to add another parquet file; ``--mode overwrite`` replaces
the table contents atomically. ``--compression lz4|zstd`` compresses uploaded
Arrow record batches on the Flight wire.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa

from mdtpdb_client import MdtpFlightClient


def build_table(rows: int) -> pa.Table:
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    regions = ["eu", "us", "apac"]
    products = ["keyboard", "mouse", "monitor"]
    return pa.table(
        {
            "sale_id": pa.array(range(1, rows + 1), pa.int64()),
            "sold_at": pa.array(
                [base + timedelta(minutes=i) for i in range(rows)],
                pa.timestamp("us", tz="UTC"),
            ),
            "region": pa.array(
                [regions[i % len(regions)] for i in range(rows)],
                pa.string(),
            ),
            "product": pa.array(
                [products[i % len(products)] for i in range(rows)],
                pa.string(),
            ),
            "amount": pa.array(
                [round(10.0 + (i % 90) * 1.25, 2) for i in range(rows)],
                pa.float64(),
            ),
        }
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uri", default="grpc://127.0.0.1:8815")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--database", default="demo")
    parser.add_argument("--table", default="flight_sales")
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--mode", choices=("append", "overwrite"), default="overwrite")
    parser.add_argument(
        "--compression",
        choices=("lz4", "zstd"),
        help="compress uploaded Arrow record batches",
    )
    parser.add_argument(
        "--tls-ca",
        type=Path,
        help="CA certificate for grpc+tls:// (PEM)",
    )
    args = parser.parse_args()

    tls_root = args.tls_ca.read_bytes() if args.tls_ca else None

    with MdtpFlightClient(args.uri, tls_root_certs=tls_root) as client:
        health = client.health()
        print(f"server version={health['version']} sessions={health['sessions']}")

        client.login(
            user=args.user,
            password=args.password,
            database=args.database,
        )

        table = build_table(args.rows)
        result = client.put(
            table,
            args.table,
            mode=args.mode,
            compression=args.compression,
        )
        print(json.dumps(result, indent=2, default=str))

        summary = client.query(
            f"select count(*) as rows, round(sum(amount), 2) as total "
            f"from {args.table}"
        )
        print("table summary:", summary.to_pylist()[0])

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
