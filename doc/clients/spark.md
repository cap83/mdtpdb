# Spark

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: `mdtpdb-spark` — a batch DataFrameWriter sink. Reading and Structured
Streaming are not provided. Nested `struct`, `array` and `map` are rejected by
the connector.

New scalar types are loaded through the supported Spark primitive types into
an existing table:

| Spark value | MDTPDB target |
|---|---|
| `DecimalType(38,0)` | `HUGEINT` |
| `StringType` | `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`, `TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS`, `INTERVAL`, `BIT`, `UNION`, `GEOMETRY`, `VARIANT` |
| `TimestampType`/`TimestampNTZType` | `TIMESTAMP_S`/`TIMESTAMP_MS` (value is converted to second/millisecond precision); use `StringType` for `TIMESTAMP_NS` |
| `BooleanType`, `ByteType`, `ShortType`, `IntegerType`, `LongType`, `FloatType`, `DoubleType`, `BinaryType`, `DateType` | Core types; target values are checked by MDTPDB |

For the string-target types send the exact text form: `UHUGEINT`/`BIGNUM`
decimal strings, `TIME_NS`/`TIMESTAMP_*`/`TIMETZ`/`INTERVAL`/`BIT` strings,
UNION JSON object, WKT geometry, VARIANT JSON. The target table must already
exist. The sink cannot read new types and cannot load arrays of them because
Spark array columns are rejected; use the PostgreSQL path or Python/Arrow for
arrays and reads.
