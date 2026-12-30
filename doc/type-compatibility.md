# DuckDB → PostgreSQL type compatibility

> This is a wire-level PostgreSQL compatibility document, not the MDTPDB
> product type contract. Supported types and their guarantees are defined in
> [the type system contract](type-system.md).

**Status:** current for `0.7.7` (DuckDB 2.0.1, unreleased after 0.7.7; with the patched riffq wheel)
**Executable source of truth:** [`tests/integration_sql/test_type_matrix.py`](../tests/integration_sql/test_type_matrix.py)
**Per-client behavior:** [client type behavior](clients/README.md)

MDTPDB receives DuckDB results as Arrow and sends them through riffq to the
PostgreSQL wire. The matrix below describes the observed PostgreSQL OID and
client value, not DuckDB's declared SQL type.

Legend:

- **exact** — OID and value preserve the DuckDB value;
- **lossy** — the value is preserved, but PostgreSQL cannot represent the
  native type or some metadata;
- **unsupported** — the current path fails explicitly.

## Matrix

| DuckDB type | Arrow type | PG OID | Client value | Status |
|---|---|---:|---|---|
| `BOOLEAN` | `bool` | 16 | `bool` | exact |
| `TINYINT` | `int8` | 21 | `int` | exact |
| `SMALLINT` | `int16` | 21 | `int` | exact |
| `INTEGER` | `int32` | 23 | `int` | exact |
| `BIGINT` | `int64` | 20 | `int` | exact |
| `HUGEINT` | `decimal128(38,0)` | 1700 | `Decimal` | exact signed 128-bit range |
| `UHUGEINT` | `string`, extension `mdtpdb.uint16` | `mdp.uint16` (1900000011) | `str` | exact unsigned 128-bit decimal |
| `BIGNUM` / `VARINT` | `string`, extension `mdtpdb.bignum` | `mdp.bignum` (1900000017) | `str` | exact arbitrary-precision decimal |
| `UTINYINT` | `uint8` | `mdp.uint1` (1900000001) | `str` | exact decimal; pguint-compatible type |
| `USMALLINT` | `uint16` | `mdp.uint2` (1900000003) | `str` | exact decimal; pguint-compatible type |
| `UINTEGER` | `uint32` | `mdp.uint4` (1900000005) | `str` | exact decimal; pguint-compatible type |
| `UBIGINT` | `uint64` | `mdp.uint8` (1900000007) | `str` | exact decimal; full unsigned range |
| `FLOAT` / `REAL` | `float32` | 700 | `float` | exact |
| `DOUBLE` | `float64` | 701 | `float` | exact |
| `DECIMAL(p,s)` | `decimal128` | 1700 | `Decimal` | exact |
| `VARCHAR` | `string` | 25 | `str` | exact |
| `BLOB` | `binary` | 17 | `bytes` | exact |
| `DATE` | `date32` | 1082 | `date` | exact |
| `TIME` | `time64[us]` | 1083 | `time` | exact with patched riffq |
| `TIME_NS` | `time64[ns]` | `mdp.time_ns` (1900000013) | `str` | exact nanoseconds; PG type is textual |
| `TIMETZ` | `string`, extension `mdtpdb.timetz` | 1266 | `timetz` | exact offset; storage is text |
| `TIMESTAMP_S` | `timestamp[s]` | 1114 | `datetime` | exact value; unit is not exposed in PG |
| `TIMESTAMP_MS` | `timestamp[ms]` | 1114 | `datetime` | exact value; unit is not exposed in PG |
| `TIMESTAMP` | `timestamp[us]` | 1114 | `datetime` | exact |
| `TIMESTAMP_NS` | `timestamp[ns]` | `mdp.timestamp_ns` (1900000015) | `str` | exact nanoseconds; PG type is textual |
| `TIMESTAMPTZ_NS` | `timestamp[ns, tz]` | `mdp.timestamptz_ns` (1900000025) | `str` | exact nanoseconds; PG type is textual in the session timezone |
| `TIMESTAMPTZ` | `timestamp[us, tz]` | 1184 | aware `datetime` | exact instant, normalized to UTC |
| `INTERVAL` | `month_day_nano_interval` | 1186 | `timedelta` | exact with patched riffq |
| `UUID` | `string` + `mdtpdb.uuid` extension | 2950 | `uuid.UUID` | exact |
| `JSON` | `string` + `arrow.json` extension | 114 | `dict` / JSON | exact type and value |
| `ENUM` | dictionary, materialized to string after catalog name/OID annotation | catalog enum type OID | `str` | exact; native PostgreSQL enum type in `pg_type`/`pg_enum`; `ENUM[]` uses its generated array OID |
| `LIST` / array | `list` | array OID by element, e.g. 1007 for `integer[]`, 1009 for `text[]` | native list | value exact; PostgreSQL element type preserved |
| `LIST` with NULL element | `list` | array OID by element | native list | value exact; NULL preserved |
| `STRUCT` | `struct` + `arrow.json` | 114 (JSON) | `dict` | JSON object; field types are lossy |
| `MAP` | `map` + `arrow.json` | 114 (JSON) | `dict` | JSON object; key/value types are lossy |
| `STRUCT[]` / `MAP[]` | `list` + JSON elements | 199 (`json[]`) | list of JSON values | JSON text elements; lossy |
| `BIT` | `string`, extension `mdtpdb.bit` | 1562 | `str` | exact value as PostgreSQL `varbit` |
| Array of an extended scalar type | `list<string>` (nested arrays: list of lists of string) | 1009 (`text[]`) | list of `str` | exact element text; SQL/catalog/`mdp_get_ddl` retain the native DuckDB array type; pguint/ENUM arrays keep their custom array OIDs |
| `UNION(member ...)` | Arrow sparse union | `mdp.union` (1900000019) | `str` (JSON) | exact tag and value; PG type is textual |
| `GEOMETRY` | `binary`, extension `geoarrow.wkb` | `mdp.geometry` (1900000021) | `str` (WKT) | exact geometry in Flight; PG is textual |
| `VARIANT` | `string`, extension `mdtpdb.variant` | `mdp.variant` (1900000023) | `str` (JSON) | exact JSON representation; PG type is textual |

- Untyped `NULL` keeps the historical `INTEGER` inference through a DuckDB
  compatibility setting; cast it explicitly when another type is intended.

## Notes

- The extended type rows require the patched riffq wheel built from the
  packaging patches. The official `riffq 0.4.1` wheel returns NULL for
  time/interval and widens unsigned values to signed/numeric built-ins.
- Unsigned types are exposed as pguint-compatible PostgreSQL types in the
  `mdp` system schema: `uint1`, `uint2`, `uint4`, `uint8`, `uint16` (and their
  `_uint*` arrays). They use fixed high OIDs (1900000001…1900000012) and text
  wire format. `UHUGEINT` is `mdp.uint16`; `BIGNUM`/`VARINT` are
  `mdp.bignum`; `TIME_NS`, `TIMESTAMP_NS`, `TIMESTAMPTZ_NS`, `UNION`, `GEOMETRY` and `VARIANT`
  are `mdp.time_ns`, `mdp.timestamp_ns`, `mdp.timestamptz_ns`, `mdp.union`, `mdp.geometry` and
  `mdp.variant`. Clients without a matching decoder receive exact text.
- `TIMETZ` uses PostgreSQL `timetz` OID `1266` through a private
  `mdtpdb.timetz` marker and a text wire form. Storage is text; older parquet
  tables may already contain UTC-normalized values; see
  [TIMETZ offset preservation](#timetz-offset-preservation).
- `TIME_NS` and `TIMESTAMP_NS` keep nanoseconds in Flight and in DuckDB.
  In PostgreSQL they are textual `mdp.time_ns`/`mdp.timestamp_ns`, `mdp.timestamptz_ns` types; the
  built-in `timestamp` OID 1114 is not used for them.
- `HUGEINT` keeps PostgreSQL `numeric` OID 1700 and Arrow `decimal128(38,0)`,
  which covers the full signed 128-bit range.
- `UUID` uses PostgreSQL UUID OID `2950` via the `mdtpdb.uuid` marker.
- `BIT` uses PostgreSQL `varbit` OID `1562` via the `mdtpdb.bit` marker.
- `LIST` NULL elements are preserved. Lists use PostgreSQL array OIDs with
  native element types: `boolean[]` 1000, `smallint[]` 1005, `integer[]` 1007,
  `text[]` 1009, `bigint[]` 1016, `real[]` 1021, `double precision[]` 1022,
  `numeric[]` 1231, `timestamp[]` 1115, `date[]` 1182, `time[]` 1183,
  `timestamptz[]` 1185, `uuid[]` 2951 and `json[]` 199.
- Strings are unbounded UTF-8 `VARCHAR`; PostgreSQL `text`/`text[]` is the
  wire mapping. `VARCHAR(n)`, `CHAR`, `BPCHAR` and `NCHAR` are rejected by the
  SQL frontends rather than silently ignoring the length/padding.
- Nested lists are rendered as PostgreSQL multidimensional arrays with the
  base element's array OID (for example `INTEGER[][]` uses 1007). The
  PostgreSQL array literal preserves NULLs and string quoting at every level.
- Managed `UUID[]` and `JSON[]` columns keep their logical element type in the
  catalog; SQL DDL/DML and Flight ingest validate element values, and reads
  cast the physical list back to the catalog type. Flight schemas for
  `UUID[]`/`JSON[]` still use Arrow strings inside the list because
  Arrow/PyArrow has no nested UUID/JSON extension vector.
- `TIMESTAMPTZ` preserves the instant but renders it in UTC; the original
  session offset is not stored on the wire.
- Named ENUM types are created with `CREATE TYPE ... AS ENUM (...)`,
  changed with `ALTER TYPE ... ADD VALUE`, and removed with `DROP TYPE`.
  Inline `ENUM('a', 'b')` columns automatically register a named catalog type
  (`enum_<hash>`), so every managed enum column has a real PostgreSQL enum
  type. `pg_type` (`typtype = 'e'`), `pg_enum`, `information_schema.columns`
  and the array type (`_name`) expose it; result and attribute OIDs use the
  catalog enum OID. `ENUM[]` values use the generated array OID. All named
  enum types live in the `mdp` system schema; `CREATE TYPE mood` defaults
  there, and `pg_type.typnamespace` points at `mdp`.
- ENUM labels are validated by SQL DML; reads cast the parquet text back to the
  catalog ENUM type, preserving declaration order. `mdp_get_ddl` emits the
  complete inline label list, so the script round-trips the values and labels
  (the catalog regenerates the same auto type name from the label set).
- A direct inline cast that was never registered in the catalog, such as
  `CAST('happy' AS ENUM('happy', 'sad'))`, remains a string (OID 25). A named
  type registered by `CREATE TYPE` is required for a custom PostgreSQL OID.
- Flight still materializes Arrow dictionaries to strings; it exposes enum
  values as plain strings and enum arrays as string lists. Creating a new
  table from a Flight dictionary column therefore creates `VARCHAR`, not a
  named ENUM; create ENUM tables with SQL DDL and load into them.
- Managed CTAS tables preserve `HUGEINT`, `UHUGEINT`, `BIGNUM`/`VARINT`,
  `TIME_NS`, `TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS`/`TIMESTAMPTZ_NS`,
  `INTERVAL`, `BIT`, `UNION`, `GEOMETRY`, `VARIANT`, and `UUID` by storing a
  text representation for parquet and casting it back on read. Tables created
  before this change cannot recover values already normalized or rounded by
  parquet (notably older `HUGEINT` files written as DOUBLE).
- `JSON` now uses PostgreSQL JSON OID 114 through the standard Arrow JSON
  extension marker. UUID uses its own OID 2950.
- Managed JSON columns preserve the JSON logical type in Parquet
  (`JsonType`/`JSON`): `CREATE TABLE`, CTAS, SQL DML and Flight
  `arrow.json` loads all round-trip as JSON. A plain Arrow string creates
  `VARCHAR` for a new table; appending it to an existing JSON table is
  converted and validated against the target column.
- See [JSON OID performance](#json-oid-performance).
- `STRUCT` and `MAP` are sent as PostgreSQL JSON (OID 114), with `STRUCT[]` /
  `MAP[]` as `json[]` (OID 199). The values are still lossy JSON conversions at
  the PostgreSQL boundary; Flight returns the native Arrow `struct`/`map`.
- Arrays of extended scalar types are text arrays on both protocol boundaries
  (`text[]` / `list<string>`); the SQL read path still restores the native
  DuckDB array type, and `mdp_get_ddl` preserves it. pguint and ENUM arrays keep
  their custom array OIDs.
- The test matrix is deliberately explicit: changing one of these behaviours
  must update both the test and this document.

## TIMETZ offset preservation

`TIMETZ` is returned as PostgreSQL `timetz` (OID `1266`). The worker detects the
DuckDB logical type, materializes a string such as `12:34:56.123456+03:00`, and
attaches the private marker `mdtpdb.timetz`; patched riffq maps it to OID 1266.
Mapping to `timestamptz` is not an option: it normalizes the instant to UTC and
loses the original offset.

Managed CTAS tables store `TIMETZ` as text and cast it back on read, so newly
created tables preserve the offset. Parquet normalized old tables to UTC before
this fix; an offset already lost there cannot be recovered.

Queries returning `TIMETZ` can be slower: the worker first inspects the result
description and then re-executes a wrapped query that casts only the `TIMETZ`
columns to text. Queries without `TIMETZ` keep the normal Arrow streaming path.
There is no `MDTPDB_TIMETZ_OFFSET` switch; the behaviour is always enabled.

## JSON OID performance

Measured on 2026-12-11 with the same server and patched riffq, changing only
`MDTPDB_JSON_OID`:

| Case | Text OID, mean | JSON OID, mean | Delta |
|---|---:|---:|---:|
| Small JSON, 300 iterations | 16.83 ms | 17.05 ms | +1.3% |
| Scalar `SELECT 42`, 300 iterations | 15.02 ms | 15.55 ms | +3.5% |
| 10 JSON columns, 200 iterations | 28.67 ms | 29.76 ms | +3.8% |
| JSON, 1000 rows, 20 iterations | 20.85 ms | 25.43 ms | +22.0% |

Server-side metadata work is in the low single digits. The 1000-row difference
is mostly client-side decoding: psycopg turns JSON OID values into Python
`dict`, while text OID returns `str`. JSON OID remains enabled by default;
`MDTPDB_JSON_OID=0` returns OID 25 and avoids that decoding. For large raw-JSON
results, cast to `VARCHAR` or disable the flag.

## Running

```bash
MDTPDB_TEST_RUN=1 MDTPDB_TEST_RIFFQ_TYPE_PATCH=1 \
  python -m pytest tests/integration_sql/test_type_matrix.py -q
```

Without the patched riffq wheel the matrix test is skipped.
