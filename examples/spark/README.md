# Spark example for MDTPDB

This example writes a small PySpark DataFrame to MDTPDB through the
[`mdtpdb-spark`](../../packages/mdtpdb-spark/README.md) `DataFrameWriter`
sink. The connector uses Arrow Flight `do_put`, not PostgreSQL DML.

## Prerequisites

- Java 17 and Apache Spark 3.5.x (tested with 3.5.10);
- a running MDTPDB server with Flight (default `grpc://127.0.0.1:8815`);
- the shaded Spark connector JAR;
- a target database, for example:

```sql
CREATE DATABASE spark_demo;
```

For the 4070 test host the Spark tooling is installed at:

- Spark: `/home/anton/tools/spark-3.5.10-bin-hadoop3`;
- environment: `/home/anton/spark-dev/env.sh`;
- connector source/build: `/home/anton/mdtpdb-spark`;
- test database/table: `spark_demo.public.spark_orders`.

## Build and run

```bash
cd packages/mdtpdb-spark
mvn -DskipTests package
```

Set the Arrow direct-buffer option for the Spark JVM:

```bash
export JAVA_TOOL_OPTIONS="--add-opens=java.base/java.nio=ALL-UNNAMED"
```

Edit the host, port and credentials in [`write_orders.py`](write_orders.py),
then submit it with the connector JAR:

```bash
spark-submit \
  --master local[2] \
  --jars /path/to/mdtpdb-spark-0.1.0.jar \
  write_orders.py
```

On the test host:

```bash
source /home/anton/spark-dev/env.sh
spark-submit \
  --master 'local[2]' \
  --jars /home/anton/mdtpdb-spark/target/mdtpdb-spark-0.1.0.jar \
  /home/anton/spark-smoke.py
```

The example writes 100 rows to `spark_demo.public.spark_orders`.

## Verify

With a PostgreSQL connection to `spark_demo`:

```sql
SELECT count(*) FROM public.spark_orders;
SELECT id, name, active, amount, event_date, event_ts, price, payload
FROM public.spark_orders
ORDER BY id
LIMIT 3;
```

The connector writes through Flight, so the DML queue must stay empty:

```sql
SELECT count(*) FROM mdp.dml_queue WHERE table_name = 'spark_orders';
```

The result should be `0`.

Supported modes and options are documented in the
[connector README](../../packages/mdtpdb-spark/README.md).

A 1-million-row read/transform/write benchmark, including stage timings and
Parquet details, is in [Spark performance results](../../doc/ru/spark-performance.md).
The reproduction script is in [`perf/`](perf/README.md).
