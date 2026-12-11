# DuckDB → PostgreSQL type compatibility

**Status:** current for `0.2.5` (with the patched riffq wheel)  
**Executable source of truth:** [`tests/integration_sql/test_type_matrix.py`](../tests/integration_sql/test_type_matrix.py)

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
| `HUGEINT` | `decimal128` | 1700 | `Decimal` | exact |
| `UTINYINT` | `uint8` | 21 | `int` | exact |
| `USMALLINT` | `uint16` | 23 | `int` | exact |
| `UINTEGER` | `uint32` | 20 | `int` | exact |
| `UBIGINT` | `uint64` | 1700 | `Decimal` | exact with patched riffq |
| `FLOAT` / `REAL` | `float32` | 700 | `float` | exact |
| `DOUBLE` | `float64` | 701 | `float` | exact |
| `DECIMAL(p,s)` | `decimal128` | 1700 | `Decimal` | exact |
| `VARCHAR` | `string` | 25 | `str` | exact |
| `BLOB` | `binary` | 17 | `bytes` | exact |
| `DATE` | `date32` | 1082 | `date` | exact |
| `TIME` | `time64[us]` | 1083 | `time` | exact with patched riffq |
| `TIMETZ` | cast to text in worker | 1266 for expressions/views/new CTAS tables; older parquet may be UTC | `timetz` | exact for expressions/views/new CTAS; old parquet data may be UTC; possible slowdown |
| `TIMESTAMP_S` | `timestamp[s]` | 1114 | `datetime` | exact |
| `TIMESTAMP_MS` | `timestamp[ms]` | 1114 | `datetime` | exact |
| `TIMESTAMP` | `timestamp[us]` | 1114 | `datetime` | exact |
| `TIMESTAMP_NS` | cast to text by default | 25 | `str` | exact nanoseconds; `MDTPDB_TIMESTAMP_NS_AS_TEXT=0` switches to OID 1114 with lossy microseconds |
| `TIMESTAMPTZ` | `timestamp[us, tz]` | 1184 | aware `datetime` | exact instant, normalized to UTC |
| `INTERVAL` | `month_day_nano_interval` | 1186 | `timedelta` | exact with patched riffq |
| `UUID` | `string` + `mdtpdb.uuid` extension | 2950 | `uuid.UUID` | exact |
| `JSON` | `string` + `arrow.json` extension | 114 | `dict` / JSON | exact type and value |
| `ENUM` | dictionary, materialized to string | 25 | `str` | value exact, native enum type lost |
| `LIST` / array | `list` | 1015 | `list[str]` | value exact; element type is `text[]`, not the native PostgreSQL array |
| `LIST` with NULL element | `list` | 1015 | `list[str/None]` | value exact; NULL preserved; element type is `text[]` |
| `STRUCT` | `struct` | 25 | JSON `str` | lossy: JSON text |
| `MAP` | `map` | 25 | JSON `str` | lossy: JSON text |
| `BIT` | cast to text + `mdtpdb.bit` extension | 1562 | `str` | exact value as PostgreSQL `varbit` |

## Notes

- The `TIME`/`INTERVAL`/`UBIGINT` rows require the patched riffq wheel built
  from `packaging/riffq/riffq-type-compat.patch`. The official `riffq 0.4.1`
  wheel returns NULL for time/interval and wraps `UBIGINT`.
- `TIMETZ` now uses PostgreSQL `timetz` OID `1266` through a private
  `mdtpdb.timetz` marker. The worker re-executes read-only results with the
  `TIMETZ` columns cast to text, so queries returning this type may be slower.
  New managed CTAS tables preserve it; older parquet tables may already contain
  UTC-normalized values; see [Option B](timetz-offset.md).
- `TIMESTAMP_NS` is returned as text with full nanoseconds by default. Set
  `MDTPDB_TIMESTAMP_NS_AS_TEXT=0` to return PostgreSQL `timestamp` OID 1114,
  which truncates to microseconds for compatibility.
- `UUID` uses PostgreSQL UUID OID `2950` via the `mdtpdb.uuid` marker.
- `BIT` uses PostgreSQL `varbit` OID `1562` via the `mdtpdb.bit` marker.
- `LIST` NULL elements are preserved. Array OID remains `1015` (`text[]`);
  native PostgreSQL element types such as `int4[]` are not emitted yet.
- `TIMESTAMPTZ` preserves the instant but renders it in UTC; the original
  session offset is not stored on the wire.
- `ENUM` values are materialized from Arrow dictionaries in the session worker.
  The native enum type is not exposed to PostgreSQL; the value is a string.
- Managed CTAS tables preserve `TIMETZ`, `INTERVAL`, `BIT`, `UUID`, and
  `TIMESTAMP_NS` by storing a text representation for parquet and casting it
  back on read. Tables created before this change cannot recover values already
  normalized by parquet.
- `JSON` now uses PostgreSQL JSON OID 114 through the standard Arrow JSON
  extension marker. UUID uses its own OID 2950.
- See [JSON OID performance impact](type-json-oid-performance.md).
- `STRUCT` and `MAP` are JSON text by design; Flight returns the native Arrow
  value.
- The test matrix is deliberately explicit: changing one of these behaviours
  must update both the test and this document.

## Running

```bash
MDTPDB_TEST_RUN=1 MDTPDB_TEST_RIFFQ_TYPE_PATCH=1 \
  python -m pytest tests/integration_sql/test_type_matrix.py -q
```

Without the patched riffq wheel the matrix test is skipped.
