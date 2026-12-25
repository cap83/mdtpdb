# Python client

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: `MdtpFlightClient` from `mdtpdb-client` — `query()`, `query_reader()`,
`execute()` and `put()`.

## Reading

`query()` and `query_reader()` return Arrow. They preserve:

- `HUGEINT` as `decimal128(38,0)`;
- `UHUGEINT`, `BIGNUM`/`VARINT`, `TIMETZ`, `BIT` and `VARIANT` as strings with
  the documented `mdtpdb.*` extension metadata;
- `TIME_NS` as `time64[ns]`; `TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS` as
  native Arrow timestamps; `INTERVAL` as `month_day_nano_interval`;
- `UNION(...)` as a sparse union; `GEOMETRY` as binary with
  `geoarrow.wkb` metadata;
- arrays of extended scalar types as `list<string>` (nested arrays as lists of
  lists of strings). The catalog and SQL still see the native DuckDB array
  type. pguint arrays and ENUM arrays keep their custom array OIDs.

`execute()` converts the same Arrow result to pandas. Two values have a
special pandas presentation:

- `TIME_NS` is returned as a string (for example
  `12:34:56.123456789`) because pandas cannot represent `time64[ns]` with
  sub-microsecond nanoseconds;
- `UNION(...)` is returned as tag-preserving JSON strings such as
  `{"i": 7}` / `{"v": "x"}`.

`TIMESTAMP_NS` remains `datetime64[ns]`, `INTERVAL` is a pandas DateOffset,
`GEOMETRY` is bytes, and `TIMETZ`/`BIT`/`VARIANT`/UHUGEINT/BIGNUM values are
strings. Use `query()` when native Arrow types are required.

## Writing

`put()` sends an Arrow table. For new tables the server derives the schema
from Arrow, so extended types need a table created with SQL `CREATE TABLE`
first. In an existing table the server converts values to the target storage
form; textual values are accepted for convenience:

- decimal strings for `UHUGEINT`/`BIGNUM`;
- `TIME_NS`/`TIMESTAMP_*`/`TIMETZ`/`INTERVAL`/`BIT` strings;
- JSON object with the member name for `UNION`; JSON for `VARIANT`;
- WKT for `GEOMETRY`;
- lists of the corresponding strings for extended arrays (JSON strings for
  `UNION`/`VARIANT` elements, WKT for geometry elements).

## Special cases

- `execute()` must not be used to infer native Arrow types for `TIME_NS` and
  `UNION`; use `query()`.
- `mdp.union` and `mdp.geometry` are not round-trip PostgreSQL type names;
  native SQL types come from `mdp_get_ddl`.
