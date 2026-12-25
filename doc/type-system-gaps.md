# MDTPDB type-system contract gaps

**Status:** initial gap list, 2026-12-21.  
**Baseline:** product contract [`type-system.md`](type-system.md), server code
0.6.0 and `main` after the contract was recorded.

This is not a complete conformance suite. It lists observed gaps between the
contract and current behaviour, grouped by priority and area. The checks were
run in a temporary database, which was removed afterwards; no new tests have
been added yet.

**Resolved after baseline — JSON:** `CREATE TABLE ... JSON` now preserves the
JSON logical type in the catalog and Parquet. CTAS, SQL DML and Flight
`arrow.json` loads preserve it as well, and invalid JSON is rejected on SQL DML
and Flight appends. The JSON rows in P0-2/P0-3 below are retained as historical
baseline observations; the other gaps remain current.

**Update after baseline — strings and lists:** the product string type is
unbounded `VARCHAR` (PG `text`/`text[]`); length-qualified and CHAR-family
declarations are rejected. `LIST` wire results use native PostgreSQL array OIDs
and element types, including multidimensional arrays for nested lists, and NULL
elements are preserved. Managed DDL/DML and Flight ingest preserve and validate
extension-element lists such as `UUID[]`/`JSON[]`; reads cast the physical
parquet list back to the catalog type. Flight schemas still expose strings
inside those list values because Arrow/PyArrow lacks a nested UUID/JSON
extension vector. The old `text[]` rows in P0-3 remain historical baseline
observations.

**Update after baseline — MAP/STRUCT:** PostgreSQL has no native MAP/STRUCT
type, so values are exposed as PostgreSQL JSON (OID 114) and their arrays as
`json[]` (OID 199). This makes metadata and result OIDs consistent while
remaining lossy at the JSON boundary; Flight still returns the native Arrow
`struct`/`map`. The historical `STRUCT`/`MAP` row in P0-3 describes the 0.6.0
baseline, not the current mapping.

## Priority summary

### P0 — the contract does not hold without these

1. There is no type gate: SQL expressions, functions, `CAST`, CTAS and DML do
   not check whether a type is supported.
2. `CREATE TABLE` loses some DuckDB types because column metadata is inferred
   from an empty parquet file instead of the DuckDB logical schema.
3. PostgreSQL metadata and DDL round-trips disagree with the product type for
   some supported types: `TINYINT`, `FLOAT`, `DECIMAL(p,s)`, `TIMESTAMPTZ`,
   `UUID`, `JSON`, `ARRAY`, `STRUCT`, `MAP`.
4. DuckDB database import and parquet-folder registration do not check types
   against the contract. Import needs an option: fail and do not import by
   default, or explicitly auto-cast unsupported types when enabled.

### P1 — needed for full support

5. The full operation set for `ARRAY`, `STRUCT` and `MAP` is neither defined nor
   verified (especially UPDATE/DELETE, aggregates, ordering, element access).
6. There is no unified schema validation on Flight input and at DML/CTAS
   boundaries.
7. Public Arrow-schema requirements for `UUID` and `JSON` are not documented
   (`uuid` and `arrow.json` extensions).
8. Behaviour for reading pre-contract tables with types outside v1 is not
   defined.

### P2 — candidates and documentation

9. Decide which candidates (`HUGEINT`, unsigned types, `TIMETZ`,
   `TIMESTAMP_S/MS/NS`, `INTERVAL`, `BIT`) will be promoted to v1.
   ENUM is now supported as a named type (`CREATE TYPE ... AS ENUM`, native
   `pg_type`/`pg_enum`, scalar and array OIDs).
10. The old [`type-compatibility.md`](type-compatibility.md) document describes
    result wire OIDs, not the type contract; it must be maintained separately or
    rewritten.
11. The existing `test_type_matrix.py` checks only result OIDs of expressions
    and currently expects success for types outside v1.

## P0-1. No supported-type enforcement

**Contract mismatch.** SQL currently accepts and returns types outside v1 and
allows them in CTAS/subqueries. There is no denied-type list or resolved-type
check in `rewrite`/the planner.

Examples that the contract should not allow today:

- explicit `CAST` to `INTERVAL`, `HUGEINT`, unsigned types, `TIMETZ`, `BIT`,
  `TIMESTAMP_NS`;
- functions and operators returning those types;
- CTAS, `INSERT ... SELECT`, views and temporary tables with such columns;
- table functions and aggregates producing unsupported types.

**Why it matters.** Without enforcement at resolved-type level, the product
contract cannot be guaranteed and CTAS can bypass it through
`CAST(... AS supported)`: function names do not determine result types, and
overloads/polymorphic functions can return different types for different
arguments.

**Where to look.** `src/mdtpdb/sql/rewrite.py`,
`src/mdtpdb/session/sql_session_worker.py`,
`src/mdtpdb/protocols/postgres/handlers/query.py`,
`src/mdtpdb/protocols/flight/flight_session_service.py`.

**Needed change.** Introduce one type registry and validate resolved types at
binding/planning and at every persistence/result boundary. A function-name list
can only be supplementary.

## P0-2. `CREATE TABLE` loses logical types

**Contract mismatch.** A PostgreSQL `CREATE TABLE` creates an empty DuckDB
table, gets/writes an empty Arrow/parquet file and registers columns through
`describe_parquet`. Some logical types are lost or changed on that path.

Observed on 0.6.0:

| DDL type | Catalog type after `CREATE TABLE` |
|---|---|
| `UUID` | `VARCHAR` |
| `JSON` | `VARCHAR` |
| `BIT` | `BLOB` |
| `TIMETZ` | `TIME` |
| `ENUM('a','b')` | `VARCHAR` |
| `HUGEINT` | `DECIMAL(38,0)` |
| `INTERVAL` | empty-parquet write error |
| `UNION(...)` | empty-parquet write error |

The ENUM row is historical: current `CREATE TABLE` preserves the ENUM labels,
auto-registers a named catalog type, and reads cast parquet text back to it.
For `UUID` and `JSON` this violates v1: they are supported types, but direct
`CREATE TABLE` does not preserve them.

**Where to look.** `src/mdtpdb/catalog/api/commands.py`,
`src/mdtpdb/catalog/operations/ddl.py`,
`src/mdtpdb/catalog/operations/writes.py`,
`src/mdtpdb/storage/files/folder_parquet.py`.

**Needed change.** Register types from the DuckDB logical schema
(`DESCRIBE`/bind result) after type validation, instead of re-inferring them
from empty parquet. Separately decide how to store special types that currently
need text packing.

## P0-3. PostgreSQL metadata and DDL round-trip

**Contract mismatch.** For some supported types, `pg_catalog` and
`information_schema` report a type other than the v1 product type, or lose type
parameters. Reconstructing DDL from that metadata produces another type; in
some cases the DDL does not create at all.

Observed on 0.6.0:

| Product type | Reflection | Result OID | DDL round-trip |
|---|---|---|---|
| `TINYINT` | `smallint` | 21 | `SMALLINT` |
| `FLOAT` | `double precision` | 700 | `DOUBLE` |
| `DECIMAL(10,2)` | `numeric` without precision/scale | 1700 | `DECIMAL(18,3)` |
| `TIMESTAMPTZ` | `timestamp without time zone` | 1184 | `TIMESTAMP` without TZ |
| `UUID` (CTAS/Flight) | `uuid` | 2950 | lost after `CREATE TABLE` |
| `JSON` (CTAS/Flight) | `json` | 114 | lost after `CREATE TABLE` |
| `ARRAY` | `text` | 1015 (`text[]`) | `VARCHAR` |
| `STRUCT` / `MAP` | `text` | 25 (JSON text) | `VARCHAR` |

**Causes.**

- the `_PG_TYPE_OIDS` mapping in
  `src/mdtpdb/protocols/postgres/handlers/introspection.py` misses some types
  and treats `FLOAT`, unsigned types, arrays and `DECIMAL` inconsistently;
- when parsing `TIMESTAMP WITH TIME ZONE` / `TIME WITH TIME ZONE`, the timezone
  suffix is stripped before the OID lookup, so the timezone is lost;
- result OIDs are built separately from Arrow types in `riffq`
  (`arrow_type_to_pgwire` plus patched markers), so metadata and results can
  disagree;
- CTAS keeps the logical type in the catalog, while `CREATE TABLE` does not
  (see P0-2).

**Needed change.** Define one canonical type registry and two explicit derived
tables: `product type -> PG metadata` and `product type -> result OID`.
Metadata needs a DDL round-trip check for every supported type.

## P0-4. DuckDB import and external parquet tables bypass type checks

### DuckDB database import

`mdp_import_duckdb(path[, name])` currently accepts only a path and a database
name. It exports every user table with `COPY (SELECT * FROM ...) TO parquet`
and registers it in the catalog. There is no check that all columns belong to
the v1 contract: if parquet writing happens not to fail, an unsupported type can
be imported; if it fails, the import rolls back, but that is not an explicit
type policy.

Needed:

- **fail and do not import** by default: validate all source table schemas
  before creating the target database and writing files; any unsupported type
  returns an error and leaves no target database/folder;
- add an explicit opt-in for auto-casting unsupported types, for example
  `unsupported_types=cast` or `auto_cast_unsupported=true` (the exact syntax is
  still to be chosen);
- the auto-cast must use one documented mapping to supported types; if no safe
  conversion exists, fail the whole import, never import a subset;
- import must remain atomic with auto-cast: either all tables are imported or
  none.

**Where to look.** `src/mdtpdb/catalog/operations/transfer.py`,
`src/mdtpdb/protocols/postgres/parsing.py`,
`src/mdtpdb/protocols/postgres/handlers/admin.py`,
`src/mdtpdb/catalog/api/commands.py`.

### Parquet folder as an external table

`CREATE EXTERNAL TABLE ... STORED AS PARQUET LOCATION` and `REGISTER TABLE ...
FROM` infer the schema through `describe_parquet` and do not validate types
against the contract. Validate the inferred schema before registration: an
unsupported type must raise an explicit error and the table must not be
registered.

Separately decide whether external tables allow read-time auto-cast (the parquet
source is read-only, so this would be a read conversion) or whether the external
folder must already contain only supported types. Default: reject. This applies
to local and S3 folders.

**Where to look.** `src/mdtpdb/storage/files/folder_parquet.py`,
`src/mdtpdb/catalog/api/commands.py`,
`src/mdtpdb/catalog/operations/ddl.py`.

## P1-5. Structured types

`ARRAY`, `STRUCT` and `MAP` load through Flight, survive CTAS and support some
DML. However:

- reflection reduces them to `text`; the original type is not recoverable from
  the PostgreSQL catalog;
- the guaranteed operation set is not defined: indexing, field/key access,
  `UPDATE`/`DELETE` on nested values, aggregates, ordering;
- nested combinations (`ARRAY<STRUCT<...>>`, `MAP<VARCHAR, ARRAY<...>>`) need
  verification on every path;
- Flight requires nested Arrow types, not JSON strings.

This is not necessarily one blocker: first decide which operations are part of
v1 for structured types, then cover them with tests.

## P1-6. Schema checks at Flight/DML/CTAS boundaries

There is currently no unified check that an input/output schema contains only
supported types.

- Flight `do_put`: the client supplies the schema; an unsupported Arrow type
  can either map to another DuckDB type or fail in parquet.
- DML: value/source types are not checked against the contract.
- CTAS/`INSERT ... SELECT`: no check.
- Both result columns and inner expressions need checking where they become
  visible in SQL.

## P1-7. Public Flight-schema requirements

For supported `UUID` and `JSON`, Flight currently requires Arrow extensions:

- `UUID` — the Arrow `uuid` extension (`pa.uuid()`);
- `JSON` — `ARROW:extension:name = arrow.json`.

If a client sends an ordinary Arrow `string`, it gets `VARCHAR`, not `UUID` or
`JSON`. The Flight loading contract must state which Arrow schema corresponds
to which product type and what happens on a mismatch.

## P1-8. Pre-contract tables and types outside v1

Catalogs created before v1 may contain columns with `INTERVAL`, `TIMESTAMP_NS`,
`BIT`, unsigned types, `ENUM`, etc. Once the type gates are enabled, decide:

- whether such tables can be read in a restricted mode;
- whether SELECT/CTAS explicitly fail only on write;
- or whether migration/conversion is required.

Without that decision, enabling the deny rules can make existing tables
unreadable.

## P2-9. Candidates for v1 extension

Decision on each candidate: `UHUGEINT`, `HUGEINT`, `TIMETZ`, `TIMESTAMP_S`,
`TIMESTAMP_MS`, `TIMESTAMP_NS`, `INTERVAL`, `BIT`. `UTINYINT`, `USMALLINT`,
`UINTEGER` and `UBIGINT` are now covered by the pguint-compatible layer in
`mdp`. For each remaining candidate:

- whether it belongs to v1 and with which operations;
- which storage/load paths preserve it;
- which PostgreSQL wire representation is acceptable.

`UNION` and DuckDB extension types remain explicitly outside the contract.

## P2-10. Documentation and tests

- [`type-compatibility.md`](type-compatibility.md) is an internal wire document;
  it now says it is not the contract, but still claims status 0.4.1 and must be
  updated after implementation.
- `tests/integration_sql/test_type_matrix.py` checks OIDs and values of SELECT
  expressions, but does not cover:
  - DDL/CTAS;
  - Flight;
  - DML INSERT/UPDATE/DELETE;
  - reflection and DDL round-trip;
  - type errors and rejection of unsupported types.
- Positive conformance tests are needed for every v1 type and negative tests
  for every rejected path (DDL, CAST, function, CTAS, VIEW, TVF, Flight, DML).
- Decide what to do with existing tests that currently expect a successful
  SELECT for types outside v1.

## Suggested order

1. Freeze the `TypeId`/type registry and canonical names.
2. Fix `CREATE TABLE` so logical types are not lost at registration.
3. Bring metadata/DDL round-trip for supported types into conformance.
4. Enable type gates in SQL/the planner and in CTAS/VIEW/INSERT SELECT.
5. Add schema validation for Flight and DML, validate DuckDB import and external
   parquet-folder registration, and implement the import `error`/`cast` option
   with rollback on any failure.
6. Add conformance and negative tests.
7. Separately define structured-type operations and the legacy-table policy.
8. Decide on candidates and, if required, extend v1.

## Open decisions

- Reject unsupported types in every visible SELECT expression, or only at
  persistence boundaries? The contract currently requires the former.
- Are `ARRAY`/`STRUCT`/`MAP` fully in v1, or only storage/loading until a
  separate conformance stage?
- Which candidate types should be promoted to v1 first?
- What should the DuckDB import option be called (`unsupported_types=error|cast`
  or a separate argument), and what is the documented auto-cast mapping?
- Should external parquet folders allow read-time auto-cast or must they already
  contain only supported types?
- How should pre-contract tables with types outside v1 be handled?
- What PostgreSQL catalog representation is acceptable for metadata round-trip
  of supported types?
