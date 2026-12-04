"""
Arrow Flight client example: health, login, upload and queries.

The script needs an existing database (create it first over the PostgreSQL
port, e.g. with psql or psycopg); Flight itself does not run catalog DDL.

Run against the test server:

    .\\.venv\\Scripts\\python.exe tools\\flight_demo.py ^
        --uri grpc://192.168.0.195:58815 ^
        --user admin --password secret --database demo

The table is overwritten by default, so the example can be run repeatedly.
Use `--mode append` to add another chunk instead.
"""

import argparse
from datetime import datetime, timezone

import pyarrow as pa

from mdtpdb.protocols.flight_client import MdtpFlightClient


def build_table() -> pa.Table:
    """A small Arrow table with the columns used in the example."""
    return pa.table(
        {
            "sale_id": pa.array([1, 2, 3, 4, 5], pa.int64()),
            "product": pa.array(["keyboard", "mouse", "monitor", "keyboard", "mouse"]),
            "amount": pa.array([49.9, 19.9, 199.0, 55.0, 21.5], pa.float64()),
            "sold_at": pa.array(
                [
                    datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
                    datetime(2026, 1, 1, 10, 5, tzinfo=timezone.utc),
                    datetime(2026, 1, 1, 10, 10, tzinfo=timezone.utc),
                    datetime(2026, 1, 2, 9, 0, tzinfo=timezone.utc),
                    datetime(2026, 1, 2, 9, 5, tzinfo=timezone.utc),
                ],
                pa.timestamp("us", tz="UTC"),
            ),
        }
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uri", default="grpc://127.0.0.1:8815")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--database", default="demo")
    parser.add_argument("--table", default="flight_demo")
    parser.add_argument(
        "--mode",
        choices=("append", "overwrite"),
        default="overwrite",
    )
    args = parser.parse_args()

    client = MdtpFlightClient(args.uri)

    # health works without a session and returns server state/counters.
    health = client.health()
    print(f"server: version={health['version']} sessions={health['sessions']}")

    # A session is required for all data operations (and for login when the
    # catalog has users).
    client.login(
        user=args.user,
        password=args.password,
        database=args.database,
    )

    try:
        # 1. Upload an Arrow table. `put` writes parquet and registers the
        #    table in the catalog on first use.
        table = build_table()
        result = client.put(
            table,
            args.table,
            database=args.database,
            mode=args.mode,
        )
        print(
            f"uploaded {result['rows']} rows to "
            f"{result['database']}.{result['schema']}.{result['table']} "
            f"(file={result['file']}, registered={result['registered']})"
        )

        # 2. Query the table as Arrow and as a pandas DataFrame.
        arrow_result = client.query(
            f"select product, count(*) as orders, round(sum(amount), 2) as revenue "
            f"from {args.table} group by product order by revenue desc"
        )
        print("\narrow rows:")
        for row in arrow_result.to_pylist():
            print(" ", row)

        print("\npandas:")
        print(arrow_result.to_pandas().to_string(index=False))

        # 3. Aggregates over the whole table.
        totals = client.query(
            f"select count(*) as rows, round(sum(amount), 2) as total "
            f"from {args.table}"
        )
        print("\ntotals:", totals.to_pylist()[0])
    finally:
        client.logout()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
