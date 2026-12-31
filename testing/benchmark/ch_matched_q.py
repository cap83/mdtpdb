import http.client
import json
import statistics
import time
from pathlib import Path

BASE = Path("/tmp/ch-tpch/queries")
SELECTED = [1, 3, 6, 9]
RUNS = 3
SETTINGS = {
    "database": "tpch",
    "join_use_nulls": "1",
    "max_threads": "4",
    "max_threads_for_indexes": "4",
    "max_memory_usage": str(2 * 1024**3),
    "max_bytes_before_external_group_by": str(1024**3),
    "max_bytes_before_external_sort": str(1024**3),
    "default_format": "TSV",
}


def load_query(number: int) -> str:
    text = (BASE / f"query_{number:02d}.sql").read_text(encoding="utf-8").strip()
    while text.endswith(";"):
        text = text[:-1].rstrip()
    return text


queries = {number: load_query(number) for number in SELECTED}
query_string = "&".join(f"{key}={value}" for key, value in SETTINGS.items())
connection = http.client.HTTPConnection("127.0.0.1", 18123, timeout=900)


def execute(sql: str):
    body = (sql + "\nFORMAT TSV\n").encode("utf-8")
    started = time.perf_counter()
    connection.request("POST", f"/?{query_string}", body=body)
    response = connection.getresponse()
    data = response.read()
    elapsed = time.perf_counter() - started
    if response.status != 200:
        raise RuntimeError(
            f"ClickHouse HTTP {response.status}: {data[:1000]!r}"
        )
    return elapsed, len(data.splitlines())


execute("SELECT 42")
for number in SELECTED:
    execute(queries[number])

per_query = {number: [] for number in SELECTED}
rows = {}
for _ in range(RUNS):
    for number in SELECTED:
        elapsed, count = execute(queries[number])
        per_query[number].append(elapsed)
        rows[number] = count

print(
    json.dumps(
        {
            "protocol": "ClickHouse HTTP persistent connection",
            "database": "tpch",
            "settings": SETTINGS,
            "queries": {
                str(number): {
                    "seconds": per_query[number],
                    "median_seconds": statistics.median(per_query[number]),
                    "rows": rows[number],
                }
                for number in SELECTED
            },
        },
        indent=2,
    )
)
