# TIMETZ offset preservation — Option B

**Status:** Option B is implemented for DuckDB expressions and views.  
**Current behaviour:** `TIMETZ` results use PostgreSQL `timetz` (OID `1266`) and
keep the offset when DuckDB still has it. Managed parquet tables are the
important caveat: DuckDB normalizes `TIMETZ` to UTC when writing parquet, so
the offset in a stored table is already lost before the worker sees it.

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

## Parquet limitation

A managed MDTPDB table stores data as parquet. DuckDB's parquet roundtrip for
`TIMETZ` normalizes the value to UTC:

```text
source:   12:34:56.123456+03
parquet:  12:34:56.123456+00
```

Therefore Option B can preserve the offset for:

- direct expressions (`SELECT TIMETZ '...+03'`);
- views that construct values with `TIMETZ`;
- any DuckDB result that still carries the offset.

It **cannot recover** an offset that parquet has already normalized in a stored
table. Preserving table data requires storing the offset as text (or changing
the parquet representation); that is a separate storage decision.

## Performance impact

**This is the main tradeoff: TIMETZ queries can become slower.**

- The normal path streams Arrow batches directly. For a result containing
  `TIMETZ`, the worker first executes the query to inspect its description and
  then re-executes a wrapped query that casts only the `TIMETZ` columns to
  DuckDB text. This **double execution** can increase latency and resource
  usage for expensive queries.
- The wrapper keeps Arrow streaming for all other columns; there is no global
  row materialization in the worker.
- The impact is limited to read-only `SELECT`/`WITH` queries that actually
  return a `TIMETZ` column. Queries without `TIMETZ` stay on the existing Arrow
  path.
- Wide results with several `TIMETZ` columns and/or expensive scans are the
  worst case.
- The conversion must be benchmarked at approximately 1, 1,000 and 100,000
  rows before enabling it by default. The current implementation is always
  enabled for `TIMETZ` results.

There is currently no `MDTPDB_TIMETZ_OFFSET` switch; all `TIMETZ` results use
Option B. If the double execution is unacceptable, an opt-in switch should be
added before wide deployment.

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
- A direct expression and a view preserve the offset.
- A managed parquet table is explicitly documented as UTC-normalized.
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
