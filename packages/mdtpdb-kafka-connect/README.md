# mdtpdb-kafka-connect

Type behavior for the new types: [Kafka Connect](../../doc/clients/kafka-connect.md).

Kafka Connect sink for MDTPDB. It converts Kafka Connect values to Arrow and
writes each batch through MDTPDB Arrow Flight `do_put`. Loading does not use
PostgreSQL DML.

## Requirements

- Java 17;
- Kafka Connect 4.4.x;
- MDTPDB with the Flight listener;
- target MDTPDB database must exist (Flight does not run `CREATE DATABASE`).

Arrow Flight Java on JDK 17 requires the Connect worker JVM to allow direct
buffer access:

```bash
export KAFKA_OPTS="--add-opens=java.base/java.nio=ALL-UNNAMED"
```

Add the option to the Kafka Connect service environment, not to the connector
configuration.

## Download and install

Prebuilt release: [kafka-connect-v0.1.0](https://github.com/cap83/mdtpdb/releases/tag/kafka-connect-v0.1.0).
It provides `mdtpdb-kafka-connect-0.1.0.jar` and its `.sha256` checksum.

```bash
mkdir -p /opt/kafka/plugins/mdtpdb-kafka-connect
cd /opt/kafka/plugins/mdtpdb-kafka-connect

curl -fLO https://github.com/cap83/mdtpdb/releases/download/kafka-connect-v0.1.0/mdtpdb-kafka-connect-0.1.0.jar
curl -fLO https://github.com/cap83/mdtpdb/releases/download/kafka-connect-v0.1.0/mdtpdb-kafka-connect-0.1.0.jar.sha256
sha256sum -c mdtpdb-kafka-connect-0.1.0.jar.sha256
```

Set `plugin.path=/opt/kafka/plugins` in the Connect worker configuration,
then restart the worker and verify the plugin:

```bash
curl http://127.0.0.1:8083/connector-plugins
```

Build from source instead:

```bash
cd packages/mdtpdb-kafka-connect
mvn -DskipTests package
mkdir -p /path/to/kafka/plugins/mdtpdb-kafka-connect
cp target/mdtpdb-kafka-connect-0.1.0.jar \
  /path/to/kafka/plugins/mdtpdb-kafka-connect/
```

## Connector configuration

```json
{
  "name": "mdtpdb-orders-sink",
  "config": {
    "connector.class": "io.mdtpdb.kafka.connect.MdtpdbFlightSinkConnector",
    "tasks.max": "1",
    "topics": "orders_events",
    "mdtpdb.host": "127.0.0.1",
    "mdtpdb.port": "8815",
    "mdtpdb.database": "kafka_demo",
    "mdtpdb.schema": "public",
    "mdtpdb.user": "admin",
    "mdtpdb.password": "secret",
    "mdtpdb.table": "orders",
    "mdtpdb.idempotent": "true"
  }
}
```

Configuration properties:

| Property | Default | Meaning |
|---|---|---|
| `mdtpdb.host` | `127.0.0.1` | Flight host |
| `mdtpdb.port` | `8815` | Flight port |
| `mdtpdb.database` | `main` | target database |
| `mdtpdb.schema` | `public` | target schema |
| `mdtpdb.user` | `admin` | MDTPDB user |
| `mdtpdb.password` | empty | MDTPDB password |
| `mdtpdb.table` | empty | `topic` name by default; `${topic}` is supported |
| `mdtpdb.tls` | `false` | use `grpc+tls` |
| `mdtpdb.tls.ca.path` | empty | PEM CA bundle for TLS |
| `mdtpdb.idempotent` | `true` | derive a stable Flight `request_id` |
| `mdtpdb.request.id.prefix` | `mdtpdb-connect` | prefix for derived request ids |

When `mdtpdb.table` is empty, each Kafka topic writes to the table with the
same name. When it is set, all matching topics write to that table; use
`${topic}` to keep one table per topic while changing the naming rule.

## Values and schema

The connector requires a Kafka Connect value schema. Use `JsonConverter` with
`value.converter.schemas.enable=true`, or an Avro/Protobuf converter that
supplies a Connect schema. Schemaless JSON values are not supported.

Supported top-level value schema: `STRUCT`. Supported field types:

- `BOOLEAN`, `INT8`, `INT16`, `INT32`, `INT64`, `FLOAT32`, `FLOAT64`;
- `STRING`, `BYTES`;
- logical `Date`, `Time`, `Timestamp`, `Decimal`.

Nested `STRUCT`, `ARRAY` and `MAP` fields are rejected in this version with a
clear task error.

Tombstones (null values) are skipped. Flight append has no delete/upsert
semantics.

## Delivery semantics

`put` sends the whole Kafka Connect batch to Flight and waits for the server
acknowledgement. Kafka Connect commits offsets after `put` returns.

By default the connector derives a `request_id` from the connector prefix,
database, schema, target table and the sorted topic/partition/offset
positions in the batch. Re-delivery of the same batch is therefore idempotent.
The connector provides at-least-once delivery, not transactional exactly-once;
a replay with a different batch composition can still duplicate rows.

## Example and performance

See [`examples/kafka`](../../examples/kafka/README.md) for a runnable connector
configuration and sample schemaful JSON messages.

The 10-million-record test (timings, Parquet files and compaction) is
documented in [Kafka performance results](../../doc/kafka-performance.md);
reproduction scripts are in
[`examples/kafka/perf`](../../examples/kafka/perf/README.md).
