# Kafka Connect load test (10M records)

These scripts reproduce the 10-million-record load test described in
[Kafka performance results](../../../doc/ru/kafka-performance.md).
The test writes schemaful JSON to Kafka and loads it through the
`mdtpdb-kafka-connect` sink into MDTPDB over Arrow Flight.

The measured run used:

- Kafka 4.4.0 and Kafka Connect 4.4.0 on localhost;
- a 4-partition topic `kafka_perf_orders`;
- 10 000 distinct schemaful JSON payloads selected randomly by
  `kafka-producer-perf-test`;
- `acks=all`, producer `lz4`, uncompressed Flight stream, Parquet `SNAPPY`;
- `consumer.override.max.poll.records=100000` on the connector.

## Files

- [`generate_payloads.py`](generate_payloads.py) — creates 10 000 deterministic
  schemaful JSON lines with `id`, `status`, `amount`;
- [`produce.sh`](produce.sh) — runs `kafka-producer-perf-test` for 10 000 000
  records and prints the producer wall time and millisecond timestamps;
- [`wait_for_rows.py`](wait_for_rows.py) — polls the target table and prints
  the load tail and total time;
- [`mdtpdb-perf-sink.json`](mdtpdb-perf-sink.json) — connector configuration
  used for the run (replace the host, port and password).

## Prerequisites

- the connector JAR installed in Kafka Connect's `plugin.path`;
- a running MDTPDB Flight listener;
- `KAFKA_OPTS=--add-opens=java.base/java.nio=ALL-UNNAMED` on the Connect JVM;
- a target database, for example `kafka_perf`;
- Python with `psycopg` for `wait_for_rows.py`.

Create the topic (4 partitions):

```bash
kafka-topics.sh --bootstrap-server 127.0.0.1:9092 \
  --create --topic kafka_perf_orders \
  --partitions 4 --replication-factor 1
```

Create the target database:

```sql
CREATE DATABASE kafka_perf;
```

Register the connector config after editing the connection settings:

```bash
curl -X POST -H 'Content-Type: application/json' \
  --data-binary @mdtpdb-perf-sink.json \
  http://127.0.0.1:8083/connectors
```

## Run

```bash
cd examples/kafka/perf

python3 generate_payloads.py \
  --rows 10000 \
  --output kafka-perf-payloads.jsonl

./produce.sh
```

`produce.sh` prints lines such as:

```text
PRODUCE_START_MS=1797858319616
PRODUCE_END_MS=1797858326376
PRODUCE_WALL_SECONDS=6.760
```

Pass those timestamps to the polling script:

```bash
python3 wait_for_rows.py \
  --dsn 'postgresql://admin:secret@127.0.0.1:55450/kafka_perf?sslmode=disable' \
  --schema public \
  --table perf_orders \
  --target-rows 10000000 \
  --produce-start-ms 1797858319616 \
  --produce-end-ms 1797858326376
```

The script prints `LOAD_END_MS`, `TAIL_SECONDS` and
`TOTAL_FROM_PRODUCE_START_SECONDS`. The connector log also contains one
`Loaded N rows ... via Arrow Flight` line per Flight batch.

Useful host overrides for `produce.sh`:

```bash
KAFKA_HOME=/path/to/kafka \
BOOTSTRAP_SERVER=127.0.0.1:9092 \
TOPIC=kafka_perf_orders \
PAYLOAD_FILE=/path/to/kafka-perf-payloads.jsonl \
./produce.sh
```

## Inspect Parquet and compaction

Active Parquet files after compaction are listed by:

```sql
SELECT file_name, size_bytes, state
FROM mdp.compaction_files
WHERE table_name = 'perf_orders'
  AND state = 'manifest';
```

Compaction history is in `mdp.compaction_runs`; table-level totals are in
`mdp.table_sizes` (this view also counts files waiting for deletion).

## Result

The measured result and Parquet details are in
[Kafka performance results](../../../doc/ru/kafka-performance.md).
