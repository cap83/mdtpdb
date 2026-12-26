import json
import statistics
import time
from datetime import datetime, timezone

import psycopg

with open("/tmp/tpch-sf10-queries.json", encoding="utf-8") as handle:
    queries = json.load(handle)

connection = psycopg.connect(
    "postgresql://admin:secret@127.0.0.1:55450/"
    "bench_tpch_sf10?sslmode=disable",
    connect_timeout=20,
    autocommit=True,
)
try:
    version = connection.execute("select mdp_version()").fetchone()[0]
    connection.execute("select count(*) from lineitem").fetchone()

    def stream():
        timings = {}
        counts = {}
        started = time.perf_counter()
        for item in queries:
            query_started = time.perf_counter()
            rows = connection.execute(item["sql"]).fetchall()
            timings[item["query"]] = time.perf_counter() - query_started
            counts[item["query"]] = len(rows)
        return time.perf_counter() - started, timings, counts

    for _ in range(1):
        stream()
    per_query = {item["query"]: [] for item in queries}
    counts = {}
    totals = []
    for _ in range(3):
        total, timings, rows = stream()
        totals.append(total)
        counts.update(rows)
        for number, elapsed in timings.items():
            per_query[number].append(elapsed)
finally:
    connection.close()

result = {
    "generated_at": datetime.now(timezone.utc).isoformat(),
    "server_version": version,
    "client": "localhost, psycopg 3.3.10",
    "database": "bench_tpch_sf10",
    "runs": 3,
    "warmup_streams": 1,
    "queries": [
        {
            "query": number,
            "median_seconds": statistics.median(per_query[number]),
            "run_seconds": per_query[number],
            "rows": counts[number],
        }
        for number in sorted(per_query)
    ],
    "total_run_seconds": totals,
    "total_median_seconds": statistics.median(totals),
    "query_set": "DuckDB tpch extension tpch_queries() (22 queries)",
}
with open("/tmp/tpch-sf10-local.json", "w", encoding="utf-8") as handle:
    json.dump(result, handle, indent=2)
    handle.write("\n")
print(json.dumps({"total_median_seconds": result["total_median_seconds"], "server_version": version}))
