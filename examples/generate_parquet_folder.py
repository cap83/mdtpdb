"""Create a small partitioned parquet folder for CREATE EXTERNAL TABLE.

The folder is readable by DuckDB through the MDTPDB server. If the server runs
in Docker, copy the generated folder under the mounted data volume first:

    docker cp examples/output/events mdtpdb:/app/data/external/events

Then use the printed SQL, or ``examples/load_parquet_folder.sql``.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent / "output" / "events",
    )
    parser.add_argument("--rows-per-part", type=int, default=20_000)
    args = parser.parse_args()

    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for month in (1, 2):
        folder = args.out / f"year=2026" / f"month={month:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        rows = args.rows_per_part
        table = pa.table(
            {
                "event_id": pa.array(
                    range(month * 1_000_000, month * 1_000_000 + rows),
                    pa.int64(),
                ),
                "event_time": pa.array(
                    [base + timedelta(minutes=i) for i in range(rows)],
                    pa.timestamp("us", tz="UTC"),
                ),
                "event_type": pa.array(
                    [["click", "view", "buy"][i % 3] for i in range(rows)],
                    pa.string(),
                ),
                "amount": pa.array(
                    [round((i % 500) * 0.5, 2) for i in range(rows)],
                    pa.float64(),
                ),
            }
        )
        path = folder / "part-000.parquet"
        pq.write_table(table, path, compression="zstd")
        print(f"wrote {path} ({rows} rows)")

    print("\nfolder:", args.out.resolve())
    print(
        "SQL:\n"
        f"  CREATE EXTERNAL TABLE events_folder\n"
        f"  STORED AS PARQUET\n"
        f"  LOCATION '{args.out.resolve()}';"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
