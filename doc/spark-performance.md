# Spark ETL performance test

Measured on the 4070 test host with:

- MDTPDB 0.5.3, Apache Spark 3.5.10, Scala 2.12.18, Java 17;
- `mdtpdb-spark` 0.1.0;
- PostgreSQL JDBC driver 42.7.15 for the Spark JDBC read;
- Spark `local[4]`, driver memory 2 GiB;
- 1 000 000 rows;
- JDBC read with 8 partitions;
- Flight write with `mdtpdb.batch.size=100000`, Spark `overwrite`.

The example generates a source table with Spark and loads it through the
Flight sink, then reads it back through Spark JDBC, transforms it in Spark SQL
and writes the result to a second Flight-backed table. The read path is JDBC;
the write path is Arrow Flight and never uses PostgreSQL DML.

## Pipeline

Source `spark_demo.public.orders_source`:

```text
id          int
status      string
amount      double
event_date  date
active      boolean
```

SQL transform:

```sql
SELECT
  id,
  upper(status) AS status,
  amount,
  round(amount * 1.2, 2) AS gross_amount,
  CASE WHEN amount >= 500 THEN 'high' ELSE 'normal' END AS tier,
  event_date,
  active
FROM orders_source
```

Target `spark_demo.public.orders_transformed` has id, status, amount,
gross_amount, tier, event_date and active.

## Timings

Five runs on the same 1 000 000-row dataset:

| Stage | Range | Median |
|---|---:|---:|
| Source generation + Flight write | 2.813–3.149 s | 2.859 s |
| Spark JDBC read + count | 2.917–3.271 s | 3.152 s |
| Spark SQL transform + count | 0.525–0.646 s | 0.607 s |
| Flight write of transformed rows | 1.920–2.192 s | 1.933 s |
| Read + transform + write | 5.449–6.153 s | 5.766 s |
| Including source generation/write | 8.788–9.444 s | 9.233 s |

The ETL write path reached about 173 000 rows/s end-to-end (1M rows in
5.766 s median), and the Flight write stage itself reached about 517 000
rows/s. The source write stage reached about 350 000 rows/s.

The source and target rows were verified with `count(*)`: both are
1 000 000. The DML queue had zero rows for `orders_source` and
`orders_transformed`.

## Parquet output

The source and target writes use Spark `overwrite`, which is coalesced to one
Spark partition; the first 100 000-row batch uses `mode=overwrite`, subsequent
batches use `mode=append`. The final active tables were:

| Table | Active files | Active bytes |
|---|---:|---:|
| `spark_demo.public.orders_source` | 10 | 6 552 647 (~6.25 MiB) |
| `spark_demo.public.orders_transformed` | 10 | 6 749 267 (~6.44 MiB) |

`mdp.table_sizes` can include files waiting for deletion after repeated
overwrites; active files are the `mdp.compaction_files` rows with
`state = 'manifest'`.

## Reproduction

Scripts and setup are in
[`examples/spark/perf`](../examples/spark/perf/README.md). The measured
command was:

```bash
spark-submit \
  --master local[4] \
  --conf spark.driver.memory=2g \
  --jars /home/anton/mdtpdb-spark/target/mdtpdb-spark-0.1.0.jar,/home/anton/spark-dev/postgresql-42.7.15.jar \
  examples/spark/perf/run_etl.py
```

The test artifacts remain in `spark_demo`: `orders_source` and
`orders_transformed`, each with 1 000 000 rows.

## Flight stream compression

The Spark connector does not expose Flight stream compression in this
release. Arrow Flight Java 12 does not provide an `IpcWriteOptions` compression
option for the client `do_put` path. The server accepts compressed Flight
streams from clients that support them (for example the Python/Airflow
clients); the Spark write path sends uncompressed Arrow batches. Parquet
compression is controlled by the MDTPDB server and was SNAPPY in these tests.
