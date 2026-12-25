# SQLAlchemy

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: `mdtpdb-sqlalchemy` and `mdtpdb+psycopg://...` connections.

## Reflection

- The custom `mdp` scalar types (`uint16`, `time_ns`, `timestamp_ns`,
  `bignum`, `union`, `geometry`, `variant`) reflect as
  `MDTPDBUserDefinedType` with a column spec such as `mdp.uint16`, instead of
  `NullType`.
- Built-in mappings remain: `HUGEINT` → `NUMERIC`; `TIMETZ` → `TIME`;
  `TIMESTAMP_S`/`TIMESTAMP_MS` → `TIMESTAMP`; `INTERVAL` → `INTERVAL`;
  `BIT` → `BIT`.
- Arrays of extended scalar types use the PostgreSQL `text[]` representation and
  reflect as `ARRAY(TEXT)`. Their SQL/catalog type stays native DuckDB and is
  available in `mdp_get_ddl`.
- pguint arrays and ENUM arrays reflect as `ARRAY(MDTPDBUserDefinedType)` with
  their `mdp`/catalog element type.
- `USER-DEFINED` types with an `mdp` or other non-`pg_catalog` schema are
  preserved; unknown types with no schema remain `NullType`.

## Values and DDL

Values are delivered by psycopg: custom types arrive as exact strings,
`HUGEINT` as `Decimal`, `TIMETZ` as an aware `time`, `INTERVAL` as
`timedelta`, and `TIMESTAMP_*` as `datetime` with the precision carried by the
server mapping. Custom type columns can be declared in DDL using
`mdp.<type>`; `mdp.union`/`mdp.geometry` are generic display types, so use
`mdp_get_ddl` when the native union signature or geometry type is required.

## Special cases

- Extended arrays are reflected as `ARRAY(TEXT)` on purpose; use SQL array
  functions on the server side, or cast the text elements in the client.
- `TIME_NS`/`TIMESTAMP_NS` are custom user-defined types, not PostgreSQL
  `timestamp`; do not assume microsecond-only conversion.
- `TIMETZ` offset preservation depends on the psycopg value path; the wire
  value is text with the original offset.
