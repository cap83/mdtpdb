# Kafka Connect example for MDTPDB

This example loads schemaful JSON records from Kafka into MDTPDB through the
[`mdtpdb-kafka-connect`](../../packages/mdtpdb-kafka-connect/README.md) sink.
The connector uses Arrow Flight `do_put`, not PostgreSQL DML.

## Prerequisites

- the prebuilt connector JAR from
  [release kafka-connect-v0.1.0](https://github.com/cap83/mdtpdb/releases/tag/kafka-connect-v0.1.0),
  installed in the Connect `plugin.path` (or built from source);
- a running MDTPDB server with Flight (default `grpc://127.0.0.1:8815`);
- Kafka 4.4.x and Kafka Connect 4.4.x;
- `KAFKA_OPTS=--add-opens=java.base/java.nio=ALL-UNNAMED` for the Connect JVM;
- `value.converter` and `key.converter` configured as `JsonConverter` with
  `schemas.enable=true` (or Avro/Protobuf converter);
- a target database, for example:

```sql
CREATE DATABASE kafka_demo;
```

## Build and install the connector

```bash
cd packages/mdtpdb-kafka-connect
mvn -DskipTests package
mkdir -p /path/to/kafka/plugins/mdtpdb-kafka-connect
cp target/mdtpdb-kafka-connect-0.1.0.jar \
  /path/to/kafka/plugins/mdtpdb-kafka-connect/
```

Set `plugin.path=/path/to/kafka/plugins` in the Connect worker and restart it.

## Register connector

Copy [`mdtpdb-orders-sink.json`](mdtpdb-orders-sink.json) and edit the host,
port, credentials and paths for your server:

```bash
curl -X POST -H 'Content-Type: application/json' \
  --data-binary @mdtpdb-orders-sink.json \
  http://127.0.0.1:8083/connectors
```

Create the topic and produce the sample schemaful JSON:

```bash
kafka-topics.sh --bootstrap-server 127.0.0.1:9092 \
  --create --topic orders_events --partitions 1 --replication-factor 1

kafka-console-producer.sh --bootstrap-server 127.0.0.1:9092 \
  --topic orders_events < orders.jsonl
```

Check connector state:

```bash
curl -s http://127.0.0.1:8083/connectors/mdtpdb-orders-sink/status
```

The task must be `RUNNING`. Query the target table:

```bash
# Use psql, DBeaver or any PostgreSQL client.
SELECT id, status, amount FROM public.orders ORDER BY id;
```

Expected rows:

```text
1 | paid | 10.0
2 | new  | 20.0
3 | paid | 7.5
```

Check that the load did not use the DML queue:

```sql
SELECT count(*) FROM mdp.dml_queue WHERE table_name = 'orders';
```

The result should be `0`.

The connector writes append-only Flight batches. To verify incremental
ingestion, produce additional JSON lines and query the table again.

A 10-million-record measurement, including stage timings and the resulting
Parquet/compaction files, is in
[Kafka performance results](../../doc/ru/kafka-performance.md). Scripts to
reproduce it are in [`perf/`](perf/README.md).
