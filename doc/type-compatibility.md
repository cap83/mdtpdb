# DuckDB → PostgreSQL type compatibility

**Status:** current for `0.2.0` (with the patched riffq wheel)  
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
| `TIMETZ` | cast to text in worker | 1266 for expressions/views; parquet tables may be UTC | `timetz` | exact for expressions/views; parquet roundtrip normalizes to UTC; possible slowdown |
| `TIMESTAMP_S` | `timestamp[s]` | 1114 | `datetime` | exact |
| `TIMESTAMP_MS` | `timestamp[ms]` | 1114 | `datetime` | exact |
| `TIMESTAMP` | `timestamp[us]` | 1114 | `datetime` | exact |
| `TIMESTAMP_NS` | `timestamp[ns]` | 1114 | `datetime` | lossy: microseconds |
| `TIMESTAMPTZ` | `timestamp[us, tz]` | 1184 | aware `datetime` | exact instant, normalized to UTC |
| `INTERVAL` | `month_day_nano_interval` | 1186 | `timedelta` | exact with patched riffq |
| `UUID` | `string` | 25 | `str` | value exact, type text |
| `JSON` | `string` + `arrow.json` extension | 114 | `dict` / JSON | exact type and value |
| `ENUM` | dictionary, materialized to string | 25 | `str` | value exact, native enum type lost |
| `LIST` / array | `list` | 1015 | `list[str]` | value exact for non-NULL primitives |
| `LIST` with NULL element | `list` | 1015 | `list[str]` | lossy: NULL becomes `""` |
| `STRUCT` | `struct` | 25 | JSON `str` | lossy: JSON text |
| `MAP` | `map` | 25 | JSON `str` | lossy: JSON text |
| `BIT` | `binary` | 17 | `bytes` | lossy: binary bytes, not PG bit text |

## Notes

- The `TIME`/`INTERVAL`/`UBIGINT` rows require the patched riffq wheel built
  from `packaging/riffq/riffq-type-compat.patch`. The official `riffq 0.4.1`
  wheel returns NULL for time/interval and wraps `UBIGINT`.
- `TIMETZ` now uses PostgreSQL `timetz` OID `1266` through a private
  `mdtpdb.timetz` marker. The worker re-executes read-only results with the
  `TIMETZ` columns cast to text, so queries returning this type may be slower.
  Managed parquet tables normalize `TIMETZ` to UTC before the worker sees it;
  see [Option B](timetz-offset.md).
- `TIMESTAMP_NS` is truncated to PostgreSQL microseconds.
- `TIMESTAMPTZ` preserves the instant but renders it in UTC; the original
  session offset is not stored on the wire.
- `ENUM` values are materialized from Arrow dictionaries in the session worker.
  The native enum type is not exposed to PostgreSQL; the value is a string.
- `LIST` NULL elements are still a known riffq-array limitation. Use JSON text
  (`to_json`) or avoid NULL elements when a PostgreSQL array is required.
- `BIT` is returned as bytes. Use `bit_string`/`to_base` in DuckDB if a textual
  bit representation is needed.
- `JSON` now uses PostgreSQL JSON OID 114 through the standard Arrow JSON
  extension marker; `UUID` remains text OID 25.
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
