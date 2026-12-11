# TIMETZ offset preservation — Option B

**Status:** design note, not implemented yet.  
**Current behaviour:** `TIMETZ` is advertised as PostgreSQL `time` (OID `1083`)
and the original offset is lost.

## Why the current path cannot keep the offset

DuckDB's Python API does keep the offset:

```python
datetime.time(12, 34, 56, 123456,
              tzinfo=datetime.timezone(datetime.timedelta(seconds=10800)))
```

But DuckDB's Arrow export represents `TIMETZ` as `time64[us]`, and Arrow
`time64` has no timezone or offset. Once the result is an Arrow batch, the
offset is gone.

Do not map `TIMETZ` to PostgreSQL `timestamptz`: `timestamptz` normalizes the
instant to UTC and does not preserve the original offset either.

## Option B — PostgreSQL `timetz` OID 1266

Use a dedicated extension marker and a PostgreSQL `timetz` result.

### Representation

- Worker detects a DuckDB logical type `TIME WITH TIME ZONE` (`TIMETZ`).
- A `TIMETZ` field is materialized as a string that includes the offset:
  ```text
  12:34:56.123456+03:00
  ```
- The Arrow field carries a private marker:
  ```text
  ARROW:extension:name = mdtpdb.timetz
  ```
- The marker survives shared memory, Flight and `normalize_for_pg` in the same
  way as the `arrow.json` marker.
- Patched riffq maps the marker to PostgreSQL `timetz` OID `1266` and uses the
  existing text encoder for the value.
- `_PG_TYPE_NAMES` in the PG frontend gains:
  ```python
  1266: "timetz"
  ```
  so DBeaver/pgJDBC `TypeInfoCache` can resolve the type.

### Pipeline

```text
DuckDB TIMETZ
  -> worker: detect TIMETZ, materialize value with tzinfo
  -> Arrow string + ARROW:extension:name=mdtpdb.timetz
  -> Flight / shared memory
  -> normalize_for_pg (preserve field metadata)
  -> riffq: field_to_pgwire -> Type::TIMETZ (1266)
  -> text encoder: "12:34:56.123456+03:00"
```

Only columns of logical type `TIMETZ` need this path.

## Performance impact

**This is the main tradeoff: TIMETZ queries can become slower.**

- The normal path streams Arrow batches directly. Option B needs row-level
  access or a per-row string conversion for each `TIMETZ` column.
- Materializing the full result in the worker can increase latency and memory
  use for large result sets.
- The impact is limited to queries that actually return a `TIMETZ` column;
  ordinary queries and other types stay on the existing Arrow path.
- Wide results with several `TIMETZ` columns and/or many rows are the worst
  case.
- The conversion must be benchmarked at approximately 1, 1,000 and 100,000
  rows before enabling it by default.

A possible rollout control is an opt-in setting such as:

```bash
MDTPDB_TIMETZ_OFFSET=1
```

This switch is **not implemented yet**; it is listed as a proposed safety
valve for the implementation.

## Compatibility notes

- The displayed offset comes from DuckDB's value, not from a timezone database;
  it is a fixed UTC offset for that value.
- PostgreSQL `timetz` itself stores a time and a fixed offset; it does not retain
  a named timezone.
- DBeaver/pgJDBC must be able to resolve OID `1266`; the type-info handler must
  return `pg_catalog.timetz`.
- Clients that do not understand `timetz` can still request
  `CAST(timestamptz_col AS VARCHAR)` or cast the value to `text` explicitly.

## Acceptance tests

- `TIMETZ '12:34:56.123456+03'` returns OID `1266` and a value with `+03:00`.
- Negative and half-hour offsets, e.g. `-05:30`, survive unchanged.
- A table column and a direct expression both preserve the offset.
- `DBeaver`/pgJDBC can inspect a `TIMETZ` column without a `pg_type` parser
  error.
- The TIMETZ benchmark records latency and memory for 1 / 1,000 / 100,000
  rows.
- Queries without `TIMETZ` must not regress.

## Alternatives

| Option | Offset | Type fidelity | Cost |
|---|---|---|---|
| Keep current `time` OID 1083 | lost | low | none |
| Return text with offset | preserved | low (`text`) | low, but clients parse text |
| **Option B: `timetz` OID 1266** | preserved | high | per-row conversion for TIMETZ; possible slowdown |
| `timestamptz` | normalized to UTC | wrong semantics | no offset preservation |
| `time` + separate offset column | preserved | schema change | application changes |
