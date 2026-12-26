import json
import statistics
import time

import duckdb
import pyarrow as pa
from mdtpdb_client import MdtpFlightClient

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
BATCH_ROWS = 1_000_000
THREADS = 4
MEMORY_LIMIT = "2GiB"

source = duckdb.connect()
source.execute(f"SET threads={THREADS}")
source.execute(f"SET memory_limit='{MEMORY_LIMIT}'")
client = MdtpFlightClient("grpc://127.0.0.1:58850")
rows_total = 0
batches_total = 0
table_results = []
started_total = time.perf_counter()
try:
    client.login(
        user="admin",
        password="secret",
        database="bench_insert_4t2g",
    )
    for table in TABLES:
        table_started = time.perf_counter()
        rows = 0
        batches = 0
        reader = source.execute(
            f"SELECT * FROM read_parquet("
            f"'/tmp/tpch-sf10-parquet/{table}.parquet')"
        ).fetch_record_batch(BATCH_ROWS)
        for batch in reader:
            if batch.num_rows == 0:
                continue
            client.put(
                pa.Table.from_batches([batch]),
                table,
                database="bench_insert_4t2g",
                mode="append",
            )
            rows += int(batch.num_rows)
            batches += 1
        table_results.append(
            {
                "table": table,
                "rows": rows,
                "batches": batches,
                "seconds": time.perf_counter() - table_started,
            }
        )
        rows_total += rows
        batches_total += batches
        print(
            f"{table}: {rows} rows, {batches} batches, "
            f"{table_results[-1]['seconds']:.2f}s",
            flush=True,
        )
finally:
    source.close()
    client.logout()
total_seconds = time.perf_counter() - started_total
print(
    json.dumps(
        {
            "protocol": "Arrow Flight put",
            "database": "bench_insert_4t2g",
            "source": "/tmp/tpch-sf10-parquet",
            "client_duckdb": {"threads": THREADS, "memory_limit": MEMORY_LIMIT},
            "server_workers_process_memory_mb": 2048,
            "batch_rows": BATCH_ROWS,
            "rows": rows_total,
            "batches": batches_total,
            "seconds": total_seconds,
            "rows_per_second": rows_total / total_seconds,
            "tables": table_results,
        },
        indent=2,
    )
)
