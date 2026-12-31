import json
import statistics
import time
from pathlib import Path

import duckdb

QUERY_PATH = Path("/tmp/tpch-sf10-queries-sf10.json")
query_map = {
    int(item["query"]): str(item["sql"])
    for item in json.loads(QUERY_PATH.read_text(encoding="utf-8"))
}
selected = [1, 3, 6, 9]
runs = 3
threads = 4
memory_limit = "2GiB"
TABLES = (
    "nation",
    "region",
    "part",
    "supplier",
    "partsupp",
    "customer",
    "orders",
    "lineitem",
)

con = duckdb.connect(":memory:")
con.execute(f"SET threads={threads}")
con.execute(f"SET memory_limit='{memory_limit}'")
con.execute(
    "CREATE VIEW lineitem AS SELECT * FROM read_parquet("
    "'/path/to/mdtpdb-data/bench_tpch_flight_1m/public/lineitem/*.parquet')"
)
for table in (
    "nation",
    "region",
    "part",
    "supplier",
    "partsupp",
    "customer",
    "orders",
):
    con.execute(
        f'CREATE VIEW "{table}" AS SELECT * FROM read_parquet('
        f"'/path/to/mdtpdb-data/bench_tpch_flight_1m/public/{table}/*.parquet')"
    )
settings = con.execute(
    "SELECT current_setting('threads') AS threads, "
    "current_setting('memory_limit') AS memory_limit"
).fetchall()
con.execute("SELECT 42 AS warmed").fetchall()
for q in selected:
    con.execute(query_map[q]).fetchall()
measured = {q: [] for q in selected}
rows = {}
for _ in range(runs):
    for q in selected:
        started = time.perf_counter()
        result = con.execute(query_map[q]).fetchall()
        measured[q].append(time.perf_counter() - started)
        rows[q] = len(result)

print(
    json.dumps(
        {
            "protocol": "DuckDB direct over same Parquet files",
            "database": "bench_tpch_flight_1m",
            "settings": settings,
            "queries": {
                str(q): {
                    "seconds": measured[q],
                    "median_seconds": statistics.median(measured[q]),
                    "rows": rows[q],
                }
                for q in selected
            },
        },
        indent=2,
    )
)

