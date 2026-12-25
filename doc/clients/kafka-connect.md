# Kafka Connect

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: `mdtpdb-kafka-connect` — a sink connector. It writes batches through
Arrow Flight and does not provide a read API.

Only top-level Connect scalar types are accepted; structs, arrays and maps are
not supported. Use an existing MDTPDB table for extended types:

- `HUGEINT`: Connect `Decimal` or string;
- `UHUGEINT`, `BIGNUM`/`VARINT`: decimal string;
- `TIME_NS`, `TIMESTAMP_NS`: string (Connect timestamp is millisecond-based and
  loses nanoseconds);
- `TIMETZ`, `TIMESTAMP_S`, `TIMESTAMP_MS`, `INTERVAL`, `BIT`: exact string;
- `UNION`: JSON object with member name; `GEOMETRY`: WKT; `VARIANT`: JSON.

The target table must be created by SQL DDL. Extended arrays are not supported
by this connector (no nested Connect types); use the PostgreSQL interface or
Python/Arrow for arrays and reads.
