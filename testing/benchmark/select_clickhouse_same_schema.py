import http.client
import json
import statistics
import time
import urllib.parse
from pathlib import Path

QUERY_PATH = Path("/tmp/tpch-sf10-queries-sf10.json")
queries = {
    int(item["query"]): str(item["sql"])
    for item in json.loads(QUERY_PATH.read_text(encoding="utf-8"))
}
SELECTED = [1, 3, 6, 9]
RUNS = 3
SETTINGS = {
    "database": "tpch_select_ch_4t2g",
    "join_use_nulls": "1",
    "max_threads": "4",
    "max_threads_for_indexes": "4",
    "max_memory_usage": str(2 * 1024**3),
    "default_format": "TSV",
}
path = "/?" + urllib.parse.urlencode(SETTINGS)
connection = http.client.HTTPConnection("127.0.0.1", 18123, timeout=900)


def execute(sql: str):
    text = sql.strip()
    while text.endswith(";"):
        text = text[:-1].rstrip()
    body = (text + "\nFORMAT TSV\n").encode("utf-8")
    started = time.perf_counter()
    connection.request("POST", path, body=body)
    response = connection.getresponse()
    data = response.read()
    elapsed = time.perf_counter() - started
    if response.status != 200:
        raise RuntimeError(f"ClickHouse HTTP {response.status}: {data[:1000]!r}")
    return elapsed, len(data.splitlines())


execute("SELECT 42")
for q in SELECTED:
    execute(queries[q])

times = {q: [] for q in SELECTED}
rows = {}
for _ in range(RUNS):
    for q in SELECTED:
        elapsed, count = execute(queries[q])
        times[q].append(elapsed)
        rows[q] = count

print(
    json.dumps(
        {
            "protocol": "ClickHouse HTTP API, same SQL, FORMAT TSV",
            "database": SETTINGS["database"],
            "settings": SETTINGS,
            "queries": {
                str(q): {
                    "seconds": times[q],
                    "median_seconds": statistics.median(times[q]),
                    "rows": rows[q],
                }
                for q in SELECTED
            },
        },
        indent=2,
    )
)
