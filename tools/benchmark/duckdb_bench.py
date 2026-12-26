import json
import statistics
import time
from datetime import datetime, timezone

import duckdb

with open("/tmp/tpch-sf10-queries-sf10.json", encoding="utf-8") as handle:
    queries = sorted(
        ((int(item["query"]), item["sql"]) for item in json.load(handle)),
        key=lambda item: item[0],
    )

con = duckdb.connect("/tmp/tpch-sf10.db", read_only=True)


def stream():
    timings = {}
    counts = {}
    started = time.perf_counter()
    for number, sql in queries:
        query_started = time.perf_counter()
        rows = con.execute(sql).fetchall()
        timings[number] = time.perf_counter() - query_started
        counts[number] = len(rows)
    return time.perf_counter() - started, timings, counts


stream()
per_query = {number: [] for number, _ in queries}
counts = {}
totals = []
for _ in range(3):
    total, timings, row_counts = stream()
    totals.append(total)
    counts.update(row_counts)
    for number, elapsed in timings.items():
        per_query[number].append(elapsed)
con.close()
result = {
    "generated_at": datetime.now(timezone.utc).isoformat(),
    "server_version": "1.5.4",
    "client": "in-process DuckDB Python API",
    "database": "/tmp/tpch-sf10.db",
    "runs": 3,
    "warmup_streams": 1,
    "queries": [
        {
            "query": number,
            "median_seconds": statistics.median(per_query[number]),
            "run_seconds": per_query[number],
            "rows": counts[number],
        }
        for number in range(1, 23)
    ],
    "total_run_seconds": totals,
    "total_median_seconds": statistics.median(totals),
    "query_set": "DuckDB tpch extension tpch_queries() (Q11 SF10 fraction)",
}
with open("/tmp/tpch-sf10-duckdb.json", "w", encoding="utf-8") as handle:
    json.dump(result, handle, indent=2)
    handle.write("\n")
print(json.dumps({"total": result["total_median_seconds"], "runs": totals}))
