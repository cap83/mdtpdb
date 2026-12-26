import http.client
import json
import time
import urllib.parse

import duckdb
import pyarrow as pa

DB = "tpch_arrow_4t2g"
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

source = duckdb.connect("/tmp/tpch-sf10.db", read_only=True)
source.execute(f"SET threads={THREADS}")
source.execute(f"SET memory_limit='{MEMORY_LIMIT}'")
connection = http.client.HTTPConnection("127.0.0.1", 18123, timeout=900)
base_params = {
    "database": DB,
    "max_threads": "4",
    "max_insert_threads": "1",
    "max_threads_for_indexes": "4",
    "max_memory_usage": str(2 * 1024**3),
    "async_insert": "0",
    "max_insert_block_size": str(BATCH_ROWS),
    "min_insert_block_size_rows": str(BATCH_ROWS),
    "min_insert_block_size_bytes": "0",
}


def insert_batch(table: str, batch):
    table_arrow = pa.Table.from_batches([batch])
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table_arrow.schema) as writer:
        writer.write_table(table_arrow)
    body = sink.getvalue().to_pybytes()
    params = dict(base_params)
    params["query"] = f"INSERT INTO {table} FORMAT ArrowStream"
    path = "/?" + urllib.parse.urlencode(params)
    started = time.perf_counter()
    connection.request(
        "POST",
        path,
        body=body,
        headers={"Content-Type": "application/octet-stream"},
    )
    response = connection.getresponse()
    data = response.read()
    elapsed = time.perf_counter() - started
    if response.status != 200:
        raise RuntimeError(
            f"ClickHouse HTTP {response.status} for {table}: {data[:1000]!r}"
        )
    return elapsed


rows_total = 0
batches_total = 0
table_results = []
started_total = time.perf_counter()
for table in TABLES:
    table_started = time.perf_counter()
    rows = 0
    batches = 0
    reader = source.execute(
        f"SELECT * FROM {table}"
    ).fetch_record_batch(BATCH_ROWS)
    for batch in reader:
        if batch.num_rows == 0:
            continue
        insert_batch(table, batch)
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
total_seconds = time.perf_counter() - started_total
source.close()
print(
    json.dumps(
        {
            "protocol": "ClickHouse HTTP API, FORMAT ArrowStream",
            "database": DB,
            "source": "/tmp/tpch-sf10.db",
            "client_duckdb": {"threads": THREADS, "memory_limit": MEMORY_LIMIT},
            "batch_rows": BATCH_ROWS,
            "settings": base_params,
            "rows": rows_total,
            "batches": batches_total,
            "seconds": total_seconds,
            "rows_per_second": rows_total / total_seconds,
            "tables": table_results,
        },
        indent=2,
    )
)
