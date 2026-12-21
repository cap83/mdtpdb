# Spark ETL load test

This script reproduces the Spark ETL measurement described in
[Spark performance results](../../../doc/ru/spark-performance.md):

1. generate 1 000 000 source rows in Spark and load them into
   `spark_demo.public.orders_source` through the Flight sink;
2. read that table back through Spark JDBC from the MDTPDB PostgreSQL
   endpoint;
3. transform it in Spark SQL (uppercase status, gross amount, tier);
4. write the result to `spark_demo.public.orders_transformed` through the
   Flight sink.

The read path is Spark JDBC because `mdtpdb-spark` is a write only sink. The
write path is Arrow Flight and does not use PostgreSQL DML.

## Files

- [`run_etl.py`](run_etl.py) — the measured ETL job and stage timing output.

## Prerequisites

- Spark 3.5.x with Java 17 (tested with Spark 3.5.10);
- the `mdtpdb-spark` shaded JAR;
- PostgreSQL JDBC driver 42.7.15 (or a compatible version);
- a running MDTPDB Flight listener and PostgreSQL endpoint;
- a target database, for example:

```sql
CREATE DATABASE spark_demo;
```

For the direct-buffer Arrow requirement:

```bash
export JAVA_TOOL_OPTIONS="--add-opens=java.base/java.nio=ALL-UNNAMED"
```

On the 4070 host the test JARs are:

- `/home/anton/mdtpdb-spark/target/mdtpdb-spark-0.1.0.jar`;
- `/home/anton/spark-dev/postgresql-42.7.15.jar`.

## Run

```bash
cd examples/spark/perf

spark-submit \
  --master local[4] \
  --conf spark.driver.memory=2g \
  --jars /path/mdtpdb-spark-0.1.0.jar,/path/postgresql-42.7.15.jar \
  run_etl.py
```

On 4070:

```bash
source /home/anton/spark-dev/env.sh
spark-submit \
  --master local[4] \
  --conf spark.driver.memory=2g \
  --jars /home/anton/mdtpdb-spark/target/mdtpdb-spark-0.1.0.jar,/home/anton/spark-dev/postgresql-42.7.15.jar \
  examples/spark/perf/run_etl.py
```

Useful overrides:

```bash
spark-submit ... run_etl.py \
  --rows 200000 \
  --read-partitions 8 \
  --batch-size 50000 \
  --jdbc-url 'jdbc:postgresql://127.0.0.1:55450/spark_demo?sslmode=disable' \
  --host 127.0.0.1 --port 58850 \
  --database spark_demo --schema public \
  --source-table orders_source --target-table orders_transformed \
  --user admin --password secret
```

The script prints lines such as:

```text
STAGE source_write_seconds=2.859
STAGE jdbc_read_seconds=3.152 rows=1000000
STAGE transform_seconds=0.607 rows=1000000
STAGE flight_write_seconds=1.933
STAGE total_etl_seconds=5.766
STAGE total_with_source_write_seconds=9.233
```

Source and target writes use Spark `overwrite`: the write is intentionally
coalesced to one Spark partition, with the first 100 000-row Flight batch
using `mode=overwrite` and the remaining batches using `mode=append`. The
JDBC read uses `numPartitions=8`.

## Verify

With a PostgreSQL connection to `spark_demo`:

```sql
SELECT count(*) FROM public.orders_source;
SELECT count(*) FROM public.orders_transformed;

SELECT id, status, amount, gross_amount, tier, event_date, active
FROM public.orders_transformed
ORDER BY id
LIMIT 5;
```

Both tables should contain 1 000 000 rows. The DML queue must remain empty:

```sql
SELECT count(*) FROM mdp.dml_queue
WHERE table_name IN ('orders_source', 'orders_transformed');
```

The result should be `0`.

## Result

The measured results and Parquet details are in
[Spark performance results](../../../doc/ru/spark-performance.md).
