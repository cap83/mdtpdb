import json
import subprocess
import time
from pathlib import Path

DB = "tpch_insert_4t2g"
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
CLIENT = "chbench"
REPEATS = 3
CLIENT_FLAGS = [
    "--max_threads=4",
    "--max_insert_threads=1",
    "--max_threads_for_indexes=4",
    "--max_memory_usage=2147483648",
    "--async_insert=0",
    "--max_insert_block_size=1000000",
    "--min_insert_block_size_rows=1000000",
    "--min_insert_block_size_bytes=0",
]


def cli(sql: str, database: str | None = None, multiquery: bool = False):
    cmd = ["docker", "exec", "-i", CLIENT, "clickhouse-client"]
    if database:
        cmd += ["--database", database]
    if multiquery:
        cmd.append("--multiquery")
    return subprocess.run(
        cmd,
        input=sql.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )


init_sql = Path("/tmp/ch-tpch/init.sql").read_text(encoding="utf-8")
results = []
for repeat in range(REPEATS):
    cli(
        f"DROP DATABASE IF EXISTS {DB};\nCREATE DATABASE {DB};\n",
        multiquery=True,
    )
    cli(init_sql, database=DB, multiquery=True)
    per_table = []
    started_total = time.perf_counter()
    for table in TABLES:
        started = time.perf_counter()
        cli(
            f"INSERT INTO {table} FROM INFILE '/tpch/{table}.parquet' "
            "FORMAT Parquet;",
            database=DB,
        )
        per_table.append(
            {
                "table": table,
                "seconds": time.perf_counter() - started,
            }
        )
    results.append(
        {
            "seconds": time.perf_counter() - started_total,
            "tables": per_table,
        }
    )

print(
    json.dumps(
        {
            "protocol": "clickhouse-client INFILE Parquet; persistent per-table client processes",
            "database": DB,
            "source": "/tpch",
            "repeats": results,
            "client_flags": CLIENT_FLAGS,
            "note": "DDL and table recreation excluded; inserts timed only",
        },
        indent=2,
    )
)

