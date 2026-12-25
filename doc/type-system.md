# MDTPDB type system

This is the product type contract for MDTPDB. It defines the SQL types that
MDTPDB supports, the operations included in that support, and the types that
are outside the initial contract.

Storage engines, Arrow schemas, Parquet encodings and PostgreSQL wire OIDs are
implementation details. They are not the product type contract and may change
without changing the supported types below.

## Support rules

A type is **supported** only when it works across the complete MDTPDB lifecycle:

- declaration with `CREATE TABLE` and `CREATE TABLE AS SELECT`;
- loading with Arrow Flight `do_put` (create, append and overwrite);
- `INSERT`, `UPDATE` and `DELETE` through SQL DML;
- `SELECT`, `NULL` handling and the type-specific operations listed below;
- reading through SQL and Arrow Flight;
- type identity preserved by catalog metadata and DDL round-trips.

A type accepted only in an expression, or stored by one path but not another,
is not supported. Unsupported or incomplete types must fail explicitly rather
than silently changing value or type.

Current implementation gaps are tracked separately in [type system gaps](type-system-gaps.md).

## Typing gates

A type outside v1 must be rejected on every boundary where it could become
visible to a user or persisted:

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
| `UTINYINT` | 8-bit unsigned integer; PostgreSQL pguint-compatible type `mdp.uint1`. |
| `USMALLINT` | 16-bit unsigned integer; PostgreSQL pguint-compatible type `mdp.uint2`. |
| `UINTEGER` | 32-bit unsigned integer; PostgreSQL pguint-compatible type `mdp.uint4`. |
| `UBIGINT` | 64-bit unsigned integer; PostgreSQL pguint-compatible type `mdp.uint8`. |
| `FLOAT` | 32-bit IEEE floating point. |
| `DOUBLE` | 64-bit IEEE floating point. |
| `DECIMAL(p,s)` | Exact decimal, `1 <= p <= 38`, `0 <= s <= p`; precision and scale are part of the type. |
| `VARCHAR` | Variable-length UTF-8 text. |
| `BLOB` | Arbitrary byte sequence. |
| `DATE` | Calendar date. |
| `TIME` | Time of day without time zone, microsecond precision. |
| `TIMESTAMP` | Timestamp without time zone, microsecond precision. |
| `TIMESTAMPTZ` | Timestamp with time zone; values denote instants normalized to UTC. |
| `UUID` | 128-bit UUID. |
| `JSON` | Valid JSON value. |
| `ENUM('label', ...)` / named `CREATE TYPE ... AS ENUM` | Ordered set of string labels; a named PostgreSQL enum type with `pg_type`/`pg_enum` metadata and an array type. |

### Structured types

Structured types may contain any supported scalar type and may be nested.

| Type | Semantics |
|---|---|
| `ARRAY<T>` (`T[]` is accepted as SQL syntax) | Ordered, 1-based array of `T`. |
| `STRUCT<field TYPE, ...>` | Named, typed fields. |
| `MAP<K,V>` | Key-value mapping; `K` is a supported scalar type that supports equality. |

## Guaranteed operations

All supported types support:

- DDL and CTAS creation;
- Flight `do_put` creation, append and overwrite;
- SQL DML (`INSERT`, `UPDATE`, `DELETE`);
- `SELECT`, `NULL`, and assignment/storage of values;
- the type-specific operations below.

Numeric types (`TINYINT`, `SMALLINT`, `INTEGER`, `BIGINT`, `UTINYINT`,
`USMALLINT`, `UINTEGER`, `UBIGINT`, `FLOAT`, `DOUBLE`, `DECIMAL`) support
arithmetic, comparison, ordering, grouping, aggregates and
numeric casts. Integer overflow and numeric invalid operations must raise an
error; they must not silently wrap.

`VARCHAR` supports comparison, ordering, grouping, length, substring,
concatenation, trimming and text casts. `BLOB` supports byte equality,
comparison, byte length, concatenation and conversion from `VARCHAR` bytes.

Temporal types support comparison, ordering, grouping, extraction,
truncation, text casts and conversions between compatible temporal types.
`TIMESTAMPTZ` arithmetic is defined on instants.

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

## Types outside the v1 contract

The following types are candidates for a later contract extension. They are not
part of the v1 guarantee and endpoints may reject them or expose incomplete
behavior:

- `UHUGEINT`;
- `HUGEINT`;
- `TIMETZ` and `TIME WITH TIME ZONE`;
- `TIMESTAMP_S`, `TIMESTAMP_MS`, `TIMESTAMP_NS`;
- `INTERVAL`;
- `BIT` / `VARBIT`.

These are not supported by the v1 contract:

- `UNION` types;
- DuckDB extension types such as geometry or variant types;
- user-defined type DDL other than named ENUM types (`CREATE TYPE ... AS ENUM`).

## Wire representation

PostgreSQL wire types, OIDs, `format_type` and Arrow schemas are client-facing
representations, not the definition of a supported type. A client must not
derive product support from a particular transport mapping. Type compatibility
details are kept separately in [type compatibility](type-compatibility.md).

Named types (ENUM and the pguint-compatible unsigned types) live in the `mdp`
system schema. The catalog wire OIDs for unsigned types are fixed high OIDs;
clients that do not know pguint still receive the exact decimal text.

A client that generates DDL from PostgreSQL catalog metadata must receive a
representation that either reproduces the MDTPDB type or explicitly marks it
as unsupported. Silent downgrade of a supported type is a conformance bug.
For executable object DDL use `SELECT mdp_get_ddl('<object>')`: the server
returns the catalog type names (for example `INTEGER[]`, `UUID[]`,
`INTEGER[][]`), avoiding lossy reconstruction from PostgreSQL OIDs/`udt_name`
or Arrow schema fields.
