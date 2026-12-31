import json
import statistics
import time
from pathlib import Path

from mdtpdb_client import MdtpFlightClient

QUERY_PATH = Path("/tmp/tpch-sf10-queries-sf10.json")
query_map = {
    int(item["query"]): str(item["sql"])
    for item in json.loads(QUERY_PATH.read_text(encoding="utf-8"))
}
selected = [1, 3, 6, 9]
runs = 3
warmups = 1
threads = 4
memory_bytes = 2 * 1024**3

client = MdtpFlightClient("grpc://127.0.0.1:58850")
out = {"protocol": "Arrow Flight", "database": "bench_select_ch_4t2g"}
try:
    client.login(
        user="admin",
        password="secret",
        database="bench_select_ch_4t2g",
    )
    out["set_resources"] = client.typed.set_session_resources(
        memory_limit_bytes=memory_bytes,
        threads=threads,
    )
    out["settings_before"] = client.query(
        "SELECT current_setting('threads') AS threads, "
        "current_setting('memory_limit') AS memory_limit"
    ).to_pylist()
    client.query("SELECT 42 AS warmed")
    for q in selected:
        client.query(query_map[q])
    measured = {q: [] for q in selected}
    rows = {}
    for _ in range(runs):
        for q in selected:
            started = time.perf_counter()
            table = client.query(query_map[q])
            measured[q].append(time.perf_counter() - started)
            rows[q] = table.num_rows
finally:
    client.logout()

out["queries"] = {
    str(q): {
        "seconds": measured[q],
        "median_seconds": statistics.median(measured[q]),
        "rows": rows[q],
    }
    for q in selected
}
print(json.dumps(out, indent=2))

