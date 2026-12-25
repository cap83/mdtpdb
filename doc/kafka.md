# Kafka support

Type behavior for the new types: [Kafka Connect](clients/kafka-connect.md).

MDTPDB has an optional Kafka Connect sink in
[`packages/mdtpdb-kafka-connect`](../packages/mdtpdb-kafka-connect/README.md).
It converts Kafka Connect values to Arrow and loads them through the MDTPDB
Arrow Flight `do_put` API. It does not load data through PostgreSQL DML.

## Checked stack

- Java 17;
- Apache Kafka 4.4.0 and Kafka Connect 4.4.0;
- Arrow Flight Java 20.0.0;
- MDTPDB with Flight enabled.

The prebuilt connector JAR and checksum are attached to
[release kafka-connect-v0.1.0](https://github.com/cap83/mdtpdb/releases/tag/kafka-connect-v0.1.0).

The Connect worker JVM must allow direct buffer access:

```bash
export KAFKA_OPTS="--add-opens=java.base/java.nio=ALL-UNNAMED"
```

## Connector behavior

- requires a Kafka Connect value schema (`JsonConverter` with
  `schemas.enable=true`, or Avro/Protobuf);
- supports a top-level `STRUCT` value with boolean, integer, floating-point,
  string, bytes and logical date/time/timestamp/decimal fields;
- nested structs, arrays and maps are rejected in this version;
- skips tombstones;
- writes `append` batches through Flight;
- target database must exist; the table is created by the first Flight load;
- default table is the Kafka topic name; `mdtpdb.table` can override it and
  supports `${topic}`;
- traces `mdtpdb.host`, `mdtpdb.port`, `mdtpdb.database`, `mdtpdb.schema`,
  `mdtpdb.user`, `mdtpdb.password`, TLS and an optional TLS CA path.

The connector waits for the Flight acknowledgement before returning from
`put`, so Kafka Connect commits offsets after the server accepted the batch.
A stable request id is derived from the target and the Kafka
topic/partition/offset positions by default. This makes replay of the same
batch idempotent; delivery remains at-least-once, not transactional
exactly-once.

## Example and manual check

The repository contains a connector configuration and schemaful JSON messages
in [`examples/kafka`](../examples/kafka/README.md). The 10-million-record
benchmark is documented in [Kafka performance results](kafka-performance.md);
the producer, polling scripts and connector configuration are in
[`examples/kafka/perf`](../examples/kafka/perf/README.md).

On the 4070 test host Kafka and Connect run from `/home/anton/kafka-dev`:

```bash
source /home/anton/kafka-dev/env.sh
/home/anton/kafka-dev/status.sh
```

The connector JAR is installed in
`/home/anton/kafka-plugins/mdtpdb-kafka-connect`. Kafka Connect listens on
`127.0.0.1:8083`; the broker is on `127.0.0.1:9092`.

Expected smoke result: topic `orders_events` contains schemaful JSON messages
and table `kafka_demo.public.orders` contains three rows, while
`mdp.dml_queue` has no `orders` entries.
