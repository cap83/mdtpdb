# mdtpdb-spark

Type behavior for the new types: [Spark](../../doc/clients/spark.md).

Spark DataFrameWriter sink for MDTPDB. It converts Spark rows to Arrow and
writes each batch through MDTPDB Arrow Flight `do_put`; it does not load data
through PostgreSQL DML.

This first version targets Spark 3.5 LTS and batch writes. Reading and
Structured Streaming are not provided.

## Requirements

- Java 17;
- Apache Spark 3.5.x / Scala 2.12 (tested with Spark 3.5.10);
- MDTPDB with the Arrow Flight listener;
- the target MDTPDB database must exist.

Spark 3.5.10 supplies Arrow 12.0.1 and Netty 4.1.96. The connector is built
against those versions and includes Flight's shaded gRPC runtime. The Spark
JVM needs direct-buffer access:

```bash
export JAVA_TOOL_OPTIONS="--add-opens=java.base/java.nio=ALL-UNNAMED"
```

For a cluster, configure it on driver and executors instead, for example:

```properties
spark.driver.extraJavaOptions=--add-opens=java.base/java.nio=ALL-UNNAMED
spark.executor.extraJavaOptions=--add-opens=java.base/java.nio=ALL-UNNAMED
```

## Build and install

```bash
cd packages/mdtpdb-spark
mvn -DskipTests package
```

Attach the shaded JAR to the Spark application:

```bash
spark-submit \
  --master local[4] \
  --jars /path/to/mdtpdb-spark-0.1.0.jar \
  your_app.py
```

The JAR is self-contained for Flight's runtime dependencies; do not add a
second Arrow version or the Kafka connector JAR to the same Spark application.

## Usage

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

Options:

| Option | Default | Meaning |
|---|---|---|
| `mdtpdb.host` | `127.0.0.1` | Flight host |
| `mdtpdb.port` | `8815` | Flight port |
| `mdtpdb.database` | `main` | target database |
| `mdtpdb.schema` | `public` | target schema |
| `mdtpdb.table` | required | target table; `path` is accepted as a fallback |
| `mdtpdb.user` | `admin` | MDTPDB user |
| `mdtpdb.password` | empty | MDTPDB password |
| `mdtpdb.batch.size` | `100000` | rows per Arrow Flight batch |
| `mdtpdb.tls` | `false` | use `grpc+tls` |
| `mdtpdb.tls.ca.path` | empty | PEM CA bundle for TLS |
| `mdtpdb.idempotent` | `true` | derive stable Flight request ids |
| `mdtpdb.request.id.prefix` | `mdtpdb-spark` | request-id prefix |

## Spark write modes

- `append` — sends Flight batches with `mode=append`.
- `overwrite` — forces one Spark partition, sends the first batch with
  `mode=overwrite` and the remaining batches with `mode=append`. An empty
  DataFrame replaces the table with a zero-row table. The target MDTPDB table
  must be non-partitioned; Flight overwrite of partitioned tables is rejected
  by the server.
- `error` / `ErrorIfExists` — checks table existence through Flight before
  writing and fails if the table exists.
- `ignore` — checks table existence through Flight and returns without
  writing if the table exists.

`dataframe.write.format("mdtpdb")` is the supported API. `insertInto`,
`saveAsTable` catalog integration and `partitionBy` are not implemented.
Use Spark's normal `.coalesce()`/`.repartition()` and `mdtpdb.batch.size` to
control parallelism and memory.

## Supported column types

Top-level primitive and logical columns are supported:

`boolean`, `byte`, `short`, `int`, `long`, `float`, `double`, `string`,
`binary`, `date`, `timestamp`, `timestamp_ntz` and `decimal`.

Nested `struct`, `array` and `map` columns are rejected with a clear error.
Rows are converted in each Spark task and sent in batches; each task opens
its own Flight session. Target table schema/type mismatch is reported by
MDTPDB.

## Delivery and retries

Each Spark write gets a random write id. Flight request ids are derived from
the write id, target table, Spark partition id and batch index. If Spark
retries the same task, repeated batches are idempotent on the MDTPDB side.
This gives at-least-once task semantics, not transactional exactly-once;
partial task failures can leave already-acknowledged batches in the table.
Tombstones are not part of the Spark row API.

## Flight stream compression

This release does not expose Arrow Flight stream compression. The Java Flight
client in Arrow 12 has no `IpcWriteOptions` compression option on the
`do_put` path. The server accepts compressed Flight streams from clients that
support them (for example the Python/Airflow clients); Spark writes
uncompressed Arrow batches. Parquet compression is controlled by the MDTPDB
server.

## Example and performance

See [`examples/spark`](../../examples/spark/README.md) for a runnable PySpark
example and manual checks. A 1-million-row read/transform/write benchmark is
documented in [Spark performance results](../../doc/spark-performance.md);
the script is in
[`examples/spark/perf`](../../examples/spark/perf/README.md).
