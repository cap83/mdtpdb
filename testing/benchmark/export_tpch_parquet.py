import os
import time

import duckdb

os.makedirs("/tmp/tpch-sf10-parquet", exist_ok=True)
con = duckdb.connect("/tmp/tpch-sf10.db", read_only=True)
for table in (
    "nation",
    "region",
    "part",
    "supplier",
    "partsupp",
    "customer",
    "orders",
    "lineitem",
):
    started = time.time()
    target = f"/tmp/tpch-sf10-parquet/{table}.parquet"
    con.execute(
        f"COPY {table} TO '{target}' (FORMAT PARQUET, COMPRESSION ZSTD)"
    )
    print(table, round(time.time() - started, 3), os.path.getsize(target))
con.close()
