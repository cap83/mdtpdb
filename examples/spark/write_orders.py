import datetime
from decimal import Decimal

from pyspark.sql import SparkSession
from pyspark.sql.types import (
    BinaryType,
    BooleanType,
    DateType,
    DecimalType,
    DoubleType,
    IntegerType,
    StringType,
    StructField,
    StructType,
    TimestampType,
)

spark = (
    SparkSession.builder
    .master("local[2]")
    .appName("mdtpdb-spark-example")
    .config("spark.ui.enabled", "false")
    .getOrCreate()
)
spark.sparkContext.setLogLevel("WARN")

schema = StructType([
    StructField("id", IntegerType(), False),
    StructField("name", StringType(), True),
    StructField("active", BooleanType(), True),
    StructField("amount", DoubleType(), True),
    StructField("event_date", DateType(), True),
    StructField("event_ts", TimestampType(), True),
    StructField("price", DecimalType(10, 2), True),
    StructField("payload", BinaryType(), True),
])

rows = [
    (
        i,
        f"name-{i}",
        i % 2 == 0,
        i + 0.5,
        datetime.date(2026, 12, 21),
        datetime.datetime(2026, 12, 21, 10, 11, 12, 123456),
        Decimal("12.34") + i,
        bytes([i % 256, (i + 1) % 256]),
    )
    for i in range(100)
]
df = spark.createDataFrame(rows, schema).repartition(4)

base_options = {
    "mdtpdb.host": "127.0.0.1",
    "mdtpdb.port": "58850",
    "mdtpdb.database": "spark_demo",
    "mdtpdb.schema": "public",
    "mdtpdb.user": "admin",
    "mdtpdb.password": "AdminTest2026!",
    "mdtpdb.table": "spark_orders",
    "mdtpdb.batch.size": "30",
}

(
    df.write.format("mdtpdb")
    .options(**base_options)
    .mode("append")
    .save()
)
print("SPARK_APPEND_OK", df.count(), flush=True)
spark.stop()
