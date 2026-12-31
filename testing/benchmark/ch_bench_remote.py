import http.client
import json
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

BASE = Path("/tmp/ch-tpch/queries")


def load_query(number: int) -> str:
    if number == 15:
        text = Path("/tmp/ch_q15_cte.sql").read_text(encoding="utf-8")
    else:
        text = (BASE / f"query_{number:02d}.sql").read_text(encoding="utf-8")
    text = text.strip()
    while text.endswith(";"):
        text = text[:-1].rstrip()
    return text


queries = [(number, load_query(number)) for number in range(1, 23)]
connection = http.client.HTTPConnection("127.0.0.1", 18123, timeout=900)
path = "/?database=tpch&join_use_nulls=1&default_format=TSV"


def execute(sql: str):
    body = (sql + "\nFORMAT TSV\n").encode("utf-8")
    started = time.perf_counter()
    connection.request("POST", path, body=body)
    response = connection.getresponse()
    data = response.read()
    elapsed = time.perf_counter() - started
    if response.status != 200:
        raise RuntimeError(
            f"ClickHouse HTTP {response.status}: {data[:500]!r}"
        )
    rows = len(data.splitlines())
    return elapsed, rows


execute("SELECT 1")
warmup = []
for number, sql in queries:
    elapsed, rows = execute(sql)
    warmup.append((number, elapsed, rows))
print("warmup", round(sum(item[1] for item in warmup), 3))

per_query = {number: [] for number, _ in queries}
rows_by_query = {}
total_runs = []
for _ in range(3):
    started = time.perf_counter()
    for number, sql in queries:
        elapsed, rows = execute(sql)
        per_query[number].append(elapsed)
        rows_by_query[number] = rows
    total_runs.append(time.perf_counter() - started)

result = {
    "generated_at": datetime.now(timezone.utc).isoformat(),
    "server_version": "26.12.7.8",
    "host": "localhost",
    "port": 18123,
    "client": "http.client persistent connection",
    "database": "tpch",
    "runs": 3,
    "warmup_streams": 1,
    "queries": [
        {
            "query": number,
            "median_seconds": statistics.median(per_query[number]),
            "run_seconds": per_query[number],
            "rows": rows_by_query[number],
        }
        for number in range(1, 23)
    ],
    "total_run_seconds": total_runs,
    "total_median_seconds": statistics.median(total_runs),
    "query_set": "ClickHouse tests/benchmarks/tpc-h (Q11 SF10 variant)",
}
Path("/tmp/tpch-sf10-clickhouse.json").write_text(
    json.dumps(result, indent=2) + "\n", encoding="utf-8"
)
print(json.dumps({"total": result["total_median_seconds"], "runs": total_runs}))
