# Spark support

Type behavior for the new types: [Spark](clients/spark.md).

MDTPDB has an optional Spark sink in
[`packages/mdtpdb-spark`](../packages/mdtpdb-spark/README.md). It implements
the Spark `DataFrameWriter` format `mdtpdb` and loads batches through the
MDTPDB Arrow Flight `do_put` API. It does not load data through PostgreSQL DML.

## Checked stack

- Java 17;
- Apache Spark 3.5.10 with Scala 2.12.18;
- Arrow 12.0.1 supplied by Spark 3.5;
- MDTPDB with Flight enabled.

The Spark driver and executors need direct-buffer access:

```bash
export JAVA_TOOL_OPTIONS="--add-opens=java.base/java.nio=ALL-UNNAMED"
```

For a cluster configure `spark.driver.extraJavaOptions` and
`spark.executor.extraJavaOptions` with the same option.

## Connector behavior

```python
df.write.format("mdtpdb") \
  .mode("append") \
  .option("mdtpdb.host", "127.0.0.1") \
  .option("mdtpdb.port", "8815") \
  .option("mdtpdb.database", "demo") \
  .option("mdtpdb.schema", "public") \
  .option("mdtpdb.table", "orders") \
  .option("mdtpdb.user", "admin") \
  .option("mdtpdb.password", "secret") \
  .save()
```

- `append` sends Flight batches in append mode.
- `overwrite` forces one Spark partition, uses `mode=overwrite` for the first
  batch and `mode=append` for later batches; an empty DataFrame replaces the
  table with a zero-row table. Flight overwrite of partitioned MDTPDB tables
  is not supported by the server.
- `error` / `ErrorIfExists` checks table existence through Flight and fails if
  the table exists.
- `ignore` skips the write if the table exists.
- Supported columns: boolean, byte, short, int, long, float, double, string,
  binary, date, timestamp, timestamp_ntz and decimal.
- Nested struct, array and map columns are rejected.
- Reading and Structured Streaming are not provided; use Spark JDBC for
  reading and a streaming connector if the source is Kafka.
- `insertInto`, `saveAsTable` catalog integration and `partitionBy` are not
  implemented.

Each write derives stable Flight request ids from a per-write id, target table,
Spark partition id and batch index. A retried task is idempotent for the same
batches; delivery remains at-least-once, not transactional exactly-once.

## Example and manual check

The repository contains a PySpark example in
[`examples/spark`](../examples/spark/README.md) and a recipe for building the
shaded JAR. The 1-million-row read/transform/write benchmark is documented in
[Spark performance results](spark-performance.md); the reproduction script is
in [`examples/spark/perf`](../examples/spark/perf/README.md). On the 4070 test
host Spark 3.5.10 is installed at
`/home/anton/tools/spark-3.5.10-bin-hadoop3`; the environment is loaded with
`/home/anton/spark-dev/env.sh`.

The functional check covers:

- a 1000-row DataFrame with 4 partitions and `mdtpdb.batch.size=300`;
- integer, string, boolean, double, date, timestamp, decimal and binary
  columns;
- append, overwrite, ErrorIfExists, Ignore and empty overwrite;
- row count 1000 after the initial append, then the mode-specific outcomes;
- `mdp.dml_queue` has no rows for the test table.

The Spark test artifacts are in the `spark_demo` database.
