# MDTPDB type system

This is the product type contract for MDTPDB. It defines the SQL types that
MDTPDB supports, the operations included in that support, and the types that
remain outside the contract. All built-in DuckDB 2.0.1 types are covered.

Storage engines, Arrow schemas, Parquet encodings and PostgreSQL wire OIDs are
implementation details. They are not the product type contract and may change
without changing the supported types below.

## Support levels

The contract has two lifecycle levels:

- **Core types** support the complete MDTPDB lifecycle: SQL `CREATE TABLE` and
  `CREATE TABLE AS SELECT`, Flight `do_put` create/append/overwrite, SQL
  `INSERT`/`UPDATE`/`DELETE`, `SELECT` and `NULL`, SQL and Flight reads, and
  catalog metadata/DDL round-trips.
- **Extended types** support the minimum lifecycle needed for analytical
  loading: SQL `CREATE TABLE` (and CTAS where DuckDB supports the type), Flight
  `do_put` append/overwrite into an existing table, `SELECT` and `NULL`,
  Flight and PostgreSQL reads, persistent Parquet storage, and catalog
  metadata/DDL round-trips. SQL DML and Flight `do_put` creation of a new
  table are DuckDB-dependent and are not part of the extended minimum.

The extended types are `HUGEINT`, `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`,
`TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS`/`TIMESTAMPTZ_NS`, `INTERVAL`, `BIT`,
`UNION`, `GEOMETRY` and `VARIANT`. Everything else in the tables below is a
core type.

Known transport exception: creating a new table from an Arrow dictionary in
Flight `do_put` materializes the dictionary as strings (VARCHAR), not as a
named ENUM. Create ENUM tables with SQL DDL and load into the existing table;
see [type compatibility](type-compatibility.md).

A type accepted only in an expression, or stored by one path but not another,
is not supported to the claimed level. Unsupported or incomplete types must
fail explicitly rather than silently changing value or type.

Remaining boundaries and historical gap status are recorded in
[type system gaps](type-system-gaps.md). Client-specific handling is documented
in [client type behavior](clients/README.md).

## Typing gates

The gates below define the requirement for a type outside the current
contract. All built-in DuckDB 2.0.1 types are covered by the tables above;
general enforcement for unknown third-party extension types remains a tracked
boundary in [type system gaps](type-system-gaps.md).

A type outside the contract must be rejected on every boundary where it could
become visible to a user or persisted:

- column types in `CREATE TABLE`, `ALTER TABLE`, `CREATE VIEW` and temporary
  tables;
- targets of `CAST` and `TRY_CAST`;
- resolved result types of expressions, functions, operators, aggregates and
  table functions;
- output schemas of CTAS, `INSERT ... SELECT` and views;
- DML values and results;
- Arrow Flight `do_put` input schemas;
- schemas of tables imported with `mdp_import_duckdb`;
- schemas inferred for external parquet tables.

The check must use the resolved SQL type, not a hand-maintained name list:
function overloads and polymorphic functions can return different types for
different arguments. A function, operator, aggregate or table function whose
resolved return type is unsupported is rejected. An explicit cast to an
unsupported target is rejected even if the value would be cast again to a
supported type later.

This applies to user-visible expression results. Internal implementation types
used inside an already-supported MDTPDB operation are not part of the SQL
surface and are not restricted by this rule. Data written before the v1
contract with an unsupported type is outside the v1 guarantee and requires an
explicit compatibility or migration policy.

## Import and external schemas

`mdp_import_duckdb` validates every imported table schema. By default it fails
and imports nothing when an unsupported type is present. An explicit opt-in may
auto-cast unsupported types to supported ones using a documented mapping; if
any table cannot be converted, the whole import fails and leaves no database.
The import is atomic.

`CREATE EXTERNAL TABLE` and `REGISTER TABLE` validate the schema inferred from
the parquet folder before registration. An unsupported type is an error and the
table is not registered. Any read-time conversion for external folders must be
explicitly enabled and documented; it must not silently change an unsupported
type into a supported one.

## Supported types (v1)

### Scalar types

| Type | Semantics |
|---|---|
| `BOOLEAN` | Boolean value. |
| `TINYINT` | 8-bit signed integer. |
| `SMALLINT` | 16-bit signed integer. |
| `INTEGER` | 32-bit signed integer. |
| `BIGINT` | 64-bit signed integer. |
| `HUGEINT` | 128-bit signed integer. |
| `UTINYINT` | 8-bit unsigned integer; PostgreSQL pguint-compatible type `mdp.uint1`. |
| `USMALLINT` | 16-bit unsigned integer; PostgreSQL pguint-compatible type `mdp.uint2`. |
| `UINTEGER` | 32-bit unsigned integer; PostgreSQL pguint-compatible type `mdp.uint4`. |
| `UBIGINT` | 64-bit unsigned integer; PostgreSQL pguint-compatible type `mdp.uint8`. |
| `UHUGEINT` | 128-bit unsigned integer; PostgreSQL type `mdp.uint16`. |
| `FLOAT` | 32-bit IEEE floating point. |
| `DOUBLE` | 64-bit IEEE floating point. |
| `DECIMAL(p,s)` | Exact decimal, `1 <= p <= 38`, `0 <= s <= p`; precision and scale are part of the type. |
| `BIGNUM` / `VARINT` | Arbitrary-precision integer; `VARINT` is an alias of `BIGNUM`. |
| `VARCHAR` | Variable-length UTF-8 text. |
| `BLOB` | Arbitrary byte sequence. |
| `BIT` / `VARBIT` | Arbitrary-length bit string. |
| `DATE` | Calendar date. |
| `TIME` | Time of day without time zone, microsecond precision. |
| `TIME_NS` | Time of day without time zone, nanosecond precision. |
| `TIMETZ` | Time of day with time zone offset. |
| `TIMESTAMP` | Timestamp without time zone, microsecond precision. |
| `TIMESTAMP_S` / `TIMESTAMP_MS` | Timestamp without time zone with second or millisecond unit. |
| `TIMESTAMP_NS` | Timestamp without time zone, nanosecond precision. |
| `TIMESTAMPTZ_NS` | Timestamp with time zone, nanosecond precision; values denote instants. |
| `TIMESTAMPTZ` | Timestamp with time zone; values denote instants normalized to UTC. |
| `INTERVAL` | Calendar-day and time interval, microsecond precision. |
| `UUID` | 128-bit UUID. |
| `JSON` | Valid JSON value. |
| `ENUM('label', ...)` / named `CREATE TYPE ... AS ENUM` | Ordered set of string labels; a named PostgreSQL enum type with `pg_type`/`pg_enum` metadata and an array type. |

### Structured types

Structured types may contain any supported scalar type and may be nested.

| Type | Semantics |
|---|---|
| `ARRAY<T>` (`T[]` is accepted as SQL syntax) | Ordered, 1-based array of `T`. Arrays of extended scalar types keep their native DuckDB type in SQL/catalog/`mdp_get_ddl`; at protocol boundaries they are exposed as text arrays (PostgreSQL `text[]`, Flight `list<string>`) with exact element text. Core scalar arrays use native element mappings. |
| `STRUCT<field TYPE, ...>` | Named, typed fields. |
| `MAP<K,V>` | Key-value mapping; `K` is a supported scalar type that supports equality. |
| `UNION(member TYPE, ...)` | Tagged union value; the member tag is part of the value. |
| `GEOMETRY` | OGC geometry value; available when the DuckDB runtime provides the geometry type. |
| `VARIANT` | DuckDB semi-structured variant value; available when the DuckDB runtime provides the variant type. |

## Guaranteed operations

All supported types support:

- SQL `CREATE TABLE` DDL (and CTAS where DuckDB supports the type);
- Flight `do_put` append and overwrite into an existing table;
- reading through Arrow Flight and through the PostgreSQL interface;
- `SELECT`, `NULL`, and assignment/storage of values;
- `mdp_get_ddl` roundtrip of the catalog type;
- the type-specific operations below.

For the extended types (`HUGEINT`, `UHUGEINT`, `BIGNUM`/`VARINT`,
`TIME_NS`, `TIMETZ`, `TIMESTAMP_S/MS/NS`, `INTERVAL`, `BIT`,
`UNION`, `GEOMETRY`, `VARIANT`) the minimum guarantee is SQL DDL creation,
Flight ingestion into an existing table, Flight read, PostgreSQL read and
persistent Parquet storage. SQL DML support for those types follows DuckDB and
is not the primary ingestion contract.

Numeric types (`TINYINT`, `SMALLINT`, `INTEGER`, `BIGINT`, `HUGEINT`,
`UTINYINT`, `USMALLINT`, `UINTEGER`, `UBIGINT`, `UHUGEINT`,
`BIGNUM`/`VARINT`, `FLOAT`, `DOUBLE`, `DECIMAL`) support arithmetic,
comparison, ordering, grouping, aggregates and numeric casts. Integer
overflow and numeric invalid operations must raise an error; they must not
silently wrap.

`VARCHAR` supports comparison, ordering, grouping, length, substring,
concatenation, trimming and text casts. `BLOB` supports byte equality,
comparison, byte length, concatenation and conversion from `VARCHAR` bytes.

Temporal types support comparison, ordering, grouping, extraction,
truncation, text casts and conversions between compatible temporal types.
`TIMESTAMPTZ` arithmetic is defined on instants. `TIME_NS` and
`TIMESTAMP_NS` keep nanosecond precision in DuckDB and Flight;
`TIMESTAMP_S` and `TIMESTAMP_MS` keep their Arrow unit in Flight. The
PostgreSQL interface exposes the nanosecond types as text types in `mdp` and
keeps the built-in `timestamp` mapping for `TIMESTAMP_S`/`TIMESTAMP_MS`.

`BIT`/`VARBIT` support bit-string storage and text conversion. `UNION`
supports its tag and tagged value through DuckDB and Flight, and is exposed
as a text type in `mdp` for PostgreSQL clients. `GEOMETRY` and `VARIANT`
require the corresponding DuckDB type to be available in the runtime;
MDTPDB does not install or load DuckDB extensions automatically.

`UUID` supports comparison, ordering, grouping and text casts. `JSON` supports
storage, JSON extraction/path operations and text casts; JSON ordering is not
part of the contract. `ENUM` supports storage, label validation, comparison
and ordering in declaration order, arrays, CTAS and DML. Inline enum columns
auto-register a named catalog type; `CREATE TYPE`, `DROP TYPE` and
`ALTER TYPE ... ADD VALUE` manage named types explicitly.

`ARRAY`, `STRUCT` and `MAP` support element/field/key access, equality where
defined by the SQL semantics, storage, Flight loading and DML. Aggregate and
ordering behavior for structured values is only guaranteed where explicitly
documented in the SQL reference.

## Example: extended types

```sql
CREATE TABLE public.extended_demo (
    id BIGINT,
    h HUGEINT,
    uh UHUGEINT,
    b BIGNUM,
    tn TIME_NS,
    ts_ns TIMESTAMP_NS,
    tz TIMETZ,
    span INTERVAL,
    bits BIT,
    u UNION(i INTEGER, v VARCHAR),
    g GEOMETRY,
    var VARIANT
);
```

Flight input normally uses the Arrow representations from the compatibility
matrix. Textual target values are also accepted for convenience: decimal
strings for `UHUGEINT`/`BIGNUM`, JSON objects with the union member name for
`UNION`, WKT for `GEOMETRY`, and JSON for `VARIANT`.

```python
import pyarrow as pa
from mdtpdb_client import MdtpFlightClient

client = MdtpFlightClient("grpc://127.0.0.1:8815")
client.login(user="admin", password="...", database="main", schema="public")
data = pa.table({
    "id": [1],
    "h": ["170141183460469231731687303715884105727"],
    "uh": ["340282366920938463463374607431768211455"],
    "b": ["123456789012345678901234567890"],
    "tn": ["12:34:56.123456789"],
    "ts_ns": ["2026-01-02 12:34:56.123456789"],
    "tz": ["12:34:56.123456+03"],
    "span": ["1 day 02:03:04.123456"],
    "bits": ["1010"],
    "u": ['{"i": 7}'],
    "g": ["POINT (0 0)"],
    "var": ['{"a": 1}'],
})
client.put(data, "extended_demo", mode="append")
result = client.query("SELECT * FROM public.extended_demo")
print(result.schema)
```

Flight returns `decimal128(38,0)` for `HUGEINT`, native temporal/interval/union
and geoarrow geometry values, and explicit string extensions for `UHUGEINT`,
`BIGNUM`/`VARINT`, `TIMETZ`, `BIT` and `VARIANT`. Through PostgreSQL the same
columns are user-defined types in `mdp` and arrive as exact text, except for
the types that keep a built-in PostgreSQL mapping. Use

```sql
SELECT mdp_get_ddl('public.extended_demo');
```

for executable DuckDB DDL. `mdp.union` and `mdp.geometry` are display types;
the native `UNION(...)` and `GEOMETRY` signatures are restored by
`mdp_get_ddl`.

## Types outside the v1 contract

All built-in scalar and structured types advertised by DuckDB 2.0.1 in the
pinned MDTPDB runtime are covered by this contract. Third-party DuckDB
extension types are supported only when the extension that provides them is
already available in the runtime; automatic extension installation is not
part of the runtime contract, and unavailability is reported as a type error.
User-defined type DDL other than named ENUM types (`CREATE TYPE ... AS ENUM`)
remains outside v1.

## Wire representation

PostgreSQL wire types, OIDs, `format_type` and Arrow schemas are client-facing
representations, not the definition of a supported type. A client must not
derive product support from a particular transport mapping. Type compatibility
details are kept separately in [type compatibility](type-compatibility.md).

Named types (ENUM, the pguint-compatible unsigned types, and the extended
text types `uint16`, `time_ns`, `timestamp_ns`, `timestamptz_ns`, `bignum`, `union`,
`geometry`, `variant`) live in the `mdp` system schema. The catalog wire OIDs
for these types are fixed high OIDs; clients that do not know a custom type
still receive its exact text representation. `HUGEINT`, `TIMESTAMPTZ`,
`TIMETZ`, `INTERVAL`, `BIT`, `TIMESTAMP_S` and `TIMESTAMP_MS` retain their
built-in PostgreSQL OIDs where those types are value-preserving. A `UNION`
signature is preserved by `mdp_get_ddl`; the PostgreSQL display type is the
generic `mdp.union` text type.

A client that generates DDL from PostgreSQL catalog metadata must receive a
representation that either reproduces the MDTPDB type or explicitly marks it
as unsupported. Silent downgrade of a supported value type is a conformance
bug. `UNION` and `GEOMETRY` are the documented exception at the PostgreSQL
display boundary: their native signatures are not encoded in the generic
`mdp.union`/`mdp.geometry` type names. For executable object DDL use
`SELECT mdp_get_ddl('<object>')`: the server returns the catalog type names
(for example `INTEGER[]`, `UUID[]`, `INTEGER[][]`, `UNION(...)`, `GEOMETRY`),
avoiding lossy reconstruction from PostgreSQL OIDs/`udt_name` or Arrow schema
fields.
