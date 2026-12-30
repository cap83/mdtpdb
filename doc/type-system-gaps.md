# MDTPDB type-system gaps

**Status:** current for `0.7.7` (2026-12-30; DuckDB 2.0.1, unreleased after 0.7.7).
**Contract:** [type-system.md](type-system.md)
**Wire matrix:** [type-compatibility.md](type-compatibility.md)
**Verification:** [`tests/integration_sql/test_type_matrix.py`](../tests/integration_sql/test_type_matrix.py) and
[`tests/integration_sql/test_extended_types.py`](../tests/integration_sql/test_extended_types.py)

This document records the remaining boundaries of the type contract. The
original 2026-12-21 gap list is closed for all built-in DuckDB 2.0.1 types;
historical details are available in git history.

## Resolved for built-in types

- All built-in DuckDB 2.0.1 scalar and structured types are listed in the
  contract, including the extended types `HUGEINT`, `UHUGEINT`,
  `BIGNUM`/`VARINT`, `TIME_NS`, `TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`/
  `TIMESTAMP_NS`/`TIMESTAMPTZ_NS`, `INTERVAL`, `BIT`, `UNION`, `GEOMETRY` and
  `VARIANT`.
- SQL `CREATE TABLE`, managed CTAS and empty-table catalog records preserve
  the logical type for these types. Types that Parquet cannot round-trip are
  stored in a documented text/JSON form and cast back by the read rewrite.
- Flight `do_put` into an existing table converts logical target types to the
  storage form and preserves them in Parquet. Flight reads use native Arrow
  where exact and explicit string extensions where Arrow has no exact form.
- Named types live in the `mdp` system schema: ENUM, pguint-compatible unsigned
  types, and the extended text types `uint16`, `time_ns`, `timestamp_ns`, `timestamptz_ns`,
  `bignum`, `union`, `geometry`, `variant`. `pg_type`, `pg_attribute`,
  `information_schema`, `format_type` and `mdp_get_ddl` preserve type identity.
- `JSON`, lists/arrays, `MAP`/`STRUCT` and named ENUM behavior previously
  recorded as gaps is covered by the current tests and the compatibility
  matrix.
- Arrays of extended scalar types (`UHUGEINT[]`, `TIME_NS[]`, `INTERVAL[]`,
  `UNION[]`, `VARIANT[]`, nested arrays, etc.) are supported at storage and
  SQL level; protocol output is an exact text array (`text[]` / list of
  strings). They no longer fail during `CREATE TABLE` or expose inconsistent
  element values.

## Remaining boundaries

### 1. General gate for unknown extension types

All built-in DuckDB 2.0.1 types are covered, but the resolved-type gate for
types outside the contract is not enforced at every SQL, CTAS, DML, Flight
and import boundary. Third-party extension types and user-defined types other
than named ENUM can therefore reach execution when the runtime provides them.
For `GEOMETRY` and `VARIANT` this is intentional when the DuckDB type is
available; for other extension types it remains an open enforcement gap.

### 2. Import and external schema validation

`mdp_import_duckdb` and parquet-folder registration still rely on DuckDB's
type names rather than validating against a closed type registry. They are
outside the minimum lifecycle for the extended types, so an imported
`HUGEINT` or another Parquet-lossy type can be downgraded on that path. A
third-party extension type encountered during import or registration is also
not rejected by the contract gate.

### 3. Lifecycle limits for extended types

Extended types have the minimum lifecycle described in the contract: SQL DDL,
Flight append/overwrite into an existing table, Flight and PostgreSQL reads,
Parquet persistence and catalog identity. SQL DML and Flight `do_put` creation
of a new table are DuckDB-dependent and are not part of the minimum guarantee.
Use SQL `CREATE TABLE` followed by Flight ingestion for those types. ENUM is
created with SQL DDL as well: a new Flight table from an Arrow dictionary
column materializes as `VARCHAR`.

### 4. PostgreSQL display types

`UNION` is exposed as the generic text type `mdp.union`, and `GEOMETRY` as the
generic text type `mdp.geometry`; their native signatures are preserved in
`mdp_get_ddl` and in the Flight schema. In particular, a CRS signature is not
encoded in the PostgreSQL type name. Executable DDL should come from
`mdp_get_ddl`, not from `pg_catalog`/`udt_name` reconstruction.

### 5. Existing files written by older versions

Older parquet files may already have lost information that newer writes
preserve, for example `HUGEINT` written as `DOUBLE` or `TIMETZ` normalized to
UTC. Current reads cannot reconstruct values that are not present in the file;
see the storage notes in [type compatibility](type-compatibility.md).

## Historical note

The baseline gap list (2026-12-21, server 0.6.0) described missing type gates,
loss of logical types in empty-parquet catalog creation, incomplete PostgreSQL
metadata/DDL round-trips, unsupported import validation, and type candidates
outside v1. Those items are either resolved for built-in types or represented
by the open boundaries above. The previous detailed P0/P1 observations remain
available in git history and are intentionally not duplicated here.
