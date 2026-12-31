import json
import time

import duckdb

with open("/tmp/tpch-sf10-queries-sf10.json", encoding="utf-8") as handle:
    queries = json.load(handle)

con = duckdb.connect("/tmp/tpch-sf10.db", read_only=True)
counts = {}
started = time.time()
for item in queries:
    counts[item["query"]] = len(con.execute(item["sql"]).fetchall())
print(json.dumps({"seconds": round(time.time() - started, 3), "row_counts": counts}, sort_keys=True))
con.close()
