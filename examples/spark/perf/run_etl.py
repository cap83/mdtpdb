import argparse
import time

from pyspark import StorageLevel
from pyspark.sql import SparkSession
from pyspark.sql.functions import col, date_add, lit, when

parser = argparse.ArgumentParser()
parser.add_argument("--rows", type=int, default=1_000_000)
parser.add_argument("--read-partitions", type=int, default=8)
parser.add_argument("--batch-size", type=int, default=100000)
parser.add_argument(
    "--jdbc-url",
    default="jdbc:postgresql://127.0.0.1:55450/spark_demo?sslmode=disable",
)
parser.add_argument("--host", default="127.0.0.1")
parser.add_argument("--port", default="58850")
parser.add_argument("--database", default="spark_demo")
parser.add_argument("--schema", default="public")
parser.add_argument("--source-table", default="orders_source")
parser.add_argument("--target-table", default="orders_transformed")
parser.add_argument("--user", default="admin")
parser.add_argument("--password", default="AdminTest2026!")
args = parser.parse_args()

spark = SparkSession.builder.appName("mdtpdb-spark-etl").config(
    "spark.ui.enabled", "false"
).getOrCreate()
spark.sparkContext.setLogLevel("WARN")


def sink_options(table):
    return {
        "mdtpdb.host": args.host,
        "mdtpdb.port": args.port,
        "mdtpdb.database": args.database,
        "mdtpdb.schema": args.schema,
        "mdtpdb.user": args.user,
        "mdtpdb.password": args.password,
        "mdtpdb.table": table,
        "mdtpdb.batch.size": str(args.batch_size),
    }


# Setup: generate the source table and load it through the Flight sink.
source_df = spark.range(0, args.rows).select(
    col("id").cast("int").alias("id"),
    when((col("id") % 4) == 0, lit("paid"))
    .when((col("id") % 4) == 1, lit("new"))
    .when((col("id") % 4) == 2, lit("shipped"))
    .otherwise(lit("cancelled"))
    .alias("status"),
    ((col("id") % 1000) + 0.5).cast("double").alias("amount"),
    date_add(lit("2026-01-01"), (col("id") % 365).cast("int")).alias("event_date"),
    ((col("id") % 2) == 0).alias("active"),
)
t0 = time.perf_counter()
source_df.write.format("mdtpdb").options(
    **sink_options(args.source_table)
).mode("overwrite").save()
t1 = time.perf_counter()
print(f"STAGE source_write_seconds={t1 - t0:.3f}", flush=True)

# ETL: JDBC read from MDTPDB.
read_df = (
    spark.read.format("jdbc")
    .option("url", args.jdbc_url)
    .option("dbtable", f"{args.schema}.{args.source_table}")
    .option("user", args.user)
    .option("password", args.password)
    .option("driver", "org.postgresql.Driver")
    .option("numPartitions", str(args.read_partitions))
    .option("partitionColumn", "id")
    .option("lowerBound", "0")
    .option("upperBound", str(args.rows))
    .option("fetchsize", "10000")
    .load()
)
read_df = read_df.persist(StorageLevel.MEMORY_AND_DISK)
t2 = time.perf_counter()
read_rows = read_df.count()
t3 = time.perf_counter()
print(f"STAGE jdbc_read_seconds={t3 - t2:.3f} rows={read_rows}", flush=True)

# Transform in Spark SQL.
read_df.createOrReplaceTempView("orders_source")
transformed = spark.sql(
    """
    SELECT
      id,
      upper(status) AS status,
      amount,
      round(amount * 1.2, 2) AS gross_amount,
      CASE WHEN amount >= 500 THEN 'high' ELSE 'normal' END AS tier,
      event_date,
      active
    FROM orders_source
    """
)
transformed = transformed.persist(StorageLevel.MEMORY_AND_DISK)
t4 = time.perf_counter()
transformed_rows = transformed.count()
t5 = time.perf_counter()
print(
    f"STAGE transform_seconds={t5 - t4:.3f} rows={transformed_rows}",
    flush=True,
)

# Write the transformed result back through Flight.
t6 = time.perf_counter()
transformed.write.format("mdtpdb").options(
    **sink_options(args.target_table)
).mode("overwrite").save()
t7 = time.perf_counter()
print(f"STAGE flight_write_seconds={t7 - t6:.3f}", flush=True)
print(f"STAGE total_etl_seconds={(t7 - t2):.3f}", flush=True)
print(f"STAGE total_with_source_write_seconds={(t7 - t0):.3f}", flush=True)

transformed.unpersist()
read_df.unpersist()
spark.stop()
