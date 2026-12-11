# Project Roadmap

**Project name:** TBD — to be chosen  
**Status:** proposal, 2026-12-09, after `0.2.0`  
**Goal:** a production-usable, single-node analytical database with a PostgreSQL
frontend, parquet storage and DuckDB execution.

This is a product/engineering roadmap, not a promise of dates. The order matters
more than the version numbers.

## Product target

The project is for teams that want:

- PostgreSQL/BI clients over analytical data;
- parquet as the storage format;
- DuckDB as the execution engine;
- a catalog, privileges and Arrow Flight ingestion around them.

It is **not** a drop-in replacement for PostgreSQL OLTP, and **not** a
multi-node warehouse in the 1.0 scope.

## Stability policy before 1.0

- Before `1.0`, compatibility and stability are **not guaranteed**.
- Breaking changes to SQL, the catalog schema, on-disk layout, packaging and
  configuration are allowed between pre-1.0 releases.
- There is **no migration guide requirement** for `0.1.x → 0.2.0`; the next
  versions may change again.
- `1.0` is the point where the supported SQL surface, catalog schema and
  metadata API are frozen and a deprecation policy starts.

## Baseline after 0.2.0

What already works:

- PostgreSQL wire frontend, Arrow Flight ingestion and parquet-backed tables;
- catalog databases/schemas/tables/views, grants, roles and default privileges;
- per-session DuckDB processes, idle suspension, cancellation and resource
  requests;
- metadata service over ZeroMQ, dirty catalog persistence and lock diagnostics;
- `pg_catalog`/`information_schema` compatibility for psql/DBeaver/JDBC;
- `pg_get_viewdef()`, view columns, EXPLAIN and prepared statements;
- metadata-only backup, compaction, metrics and Windows/Docker packaging;
- patched riffq for the main DuckDB → PostgreSQL type mismatches.

Known gaps that block production use:

1. No persistent SQL DML: permanent tables are query/CTAS/import targets, not
   normal `INSERT`/`UPDATE`/`DELETE` targets.
2. `BEGIN`/`COMMIT`/`ROLLBACK` are accepted but do not provide PostgreSQL
   transaction semantics.
3. Type compatibility still has ENUM native types, STRUCT/MAP representation,
   typed PostgreSQL arrays, and JSONB semantics open; JSON, UUID, `NULL` in
   `LIST`, BIT, TIMESTAMP_NS and TIMETZ are implemented.
4. Backup covers metadata, but full data backup/restore and restore drills are
   not complete.
5. No upstream compatibility guarantee for riffq/DataFusion-driven catalog
   behaviour.
6. Release engineering is incomplete: unsigned Windows installers, no
   reproducible/SBOM/signing policy, no automated upgrade test.
7. Single-node operations are still manual: no Helm chart, no Linux packages,
   no tracing/audit stream, no formal SLO.

## Principles

1. **No silent data loss or silent wrong answers.** An unsupported conversion
   must fail explicitly or return a documented lossy representation.
2. **PostgreSQL compatibility is a product surface.** psql, DBeaver, JDBC and
   BI tools are first-class clients; we test their real workflows.
3. **Parquet + DuckDB is the architecture.** We do not build a PostgreSQL
   storage engine or a full OLTP engine.
4. **Single-node first.** Distribution is a post-1.0 decision unless a concrete
   customer requirement changes that.
5. **Every data feature needs backup, restore and crash tests.**
6. **Explicit unsupported > fake supported.** No no-op transactions or
   silently truncated values.

## Phase 0.3 — Compatibility, correctness and identity

**Target:** 4–6 weeks after 0.2.0  
**Theme:** make the existing feature set trustworthy and choose the public name.

### Scope

**Type contract**

- Complete the DuckDB → PostgreSQL type matrix.
- ENUM/dictionary: decide whether to expose a native PostgreSQL enum type.
- `LIST`: optionally emit typed PostgreSQL arrays instead of `text[]`.
- STRUCT/MAP: decide between JSON OID and composite/array representation.
- JSONB: DuckDB has no JSONB type; define client-side conversion semantics.
- `TIMETZ`: Option B is implemented for expressions/views (`timetz` OID `1266`);
  document and address the parquet UTC-normalization limitation and benchmark
  the double-execution cost before relying on it.
- Add a generated compatibility matrix to documentation and CI.

**Transaction contract**

- Replace silent `BEGIN`/`COMMIT`/`ROLLBACK` no-ops with one of:
  - a clearly documented read-only snapshot transaction; or
  - an explicit `0A000`/feature-not-supported error.
- Document what DBeaver/JDBC auto-commit users should expect.
- Never report a successful commit that did not persist anything.

**PostgreSQL client compatibility**

- Automated matrix: psql, psycopg, pgJDBC/DBeaver, SQLAlchemy smoke test.
- `pg_catalog`/`information_schema` and `EXPLAIN` coverage for views and joins.
- View column metadata and `pg_get_viewdef()` regression.
- Fix high-impact issues found by DBeaver DDL/data-editing workflows.

**Identity and brand (name not chosen yet)**

- The public project name is **not chosen yet**. The current acronym `MDTPDB`
  is technical and not a user-facing brand.
- Treat naming as a 0.3 decision with an explicit owner and deadline; do not
  block technical work on it.
- Criteria: short, pronounceable, searchable, no confusing DuckDB/Parquet
  collision, domain/package/trademark check, usable in CLI/Docker/docs.
- Candidate shortlist to be evaluated; no name is fixed in this roadmap.
- Keep the technical `mdtpdb` Python package, `MDTPDB_*` environment variables
  and `cap83/mdtpdb` image until a separate rename decision. Avoid a half-rename.
- Do not mass-rename README/docs/screenshots before the name is chosen; add a
  naming placeholder only.

**Release engineering**

- CI must run live integration on Linux and built-artifact tests on Windows.
- Decide code-signing path for Windows installers; if no certificate is
  available, document the SmartScreen warning and publish checksums.
- Produce SBOM and a dependency/license report.
- Add a vulnerability/secret scan to CI.

### Exit criteria

- Every supported type has a documented OID and round-trip test.
- No silent `NULL`/truncation for supported types.
- DBeaver/psql/JDBC smoke workflows pass against the built artifact.
- Transaction behaviour is explicit and documented.
- The public-name decision is recorded, or explicitly deferred with an owner.
- CI is green on Linux and Windows.

## Phase 0.4 — Partitioning and data layout

**Target:** 6–10 weeks after 0.3  
**Theme:** make large analytical tables predictable to store and scan.

### Partitioning vision

The project should use **explicit, catalog-aware partitioning**, not rely only on
directory conventions.

- **Partition specification**
  - `PARTITION BY RANGE`, `LIST` and `HASH` (at least range + list in the first
    iteration).
  - `PARTITION BY` on one or more columns; date/timestamp and low-cardinality
    dimensions are the primary targets.
  - Partition metadata is stored in the catalog: column, transform, bounds/list,
    manifest location and statistics.
- **Storage layout**
  - Internal layout: one directory per partition, one or more parquet files,
    manifest per partition.
  - External Hive-style layouts remain supported; a table can be registered
    over an existing partitioned dataset.
  - Partition values are visible in `mdp.table_partitions` and used by the
    rewriter.
- **Pruning**
  - Static pruning from query predicates and partition bounds.
  - Dynamic pruning for joins where the partition key is constrained.
  - `EXPLAIN` and query profiling must show which partitions were selected and
    how many files were skipped.
  - Only selected partition paths are passed to `read_parquet`.
- **Write path**
  - Route incoming rows to the target partition.
  - Atomic manifest promotion for new files and compaction results.
  - Per-partition compaction; avoid tiny files and unbounded partition count.
  - Backfill and repartition operations with online/offline modes.
- **Lifecycle**
  - `ALTER TABLE ... ADD/DROP/DETACH PARTITION` semantics at the catalog level.
  - Retention policies by age or partition value.
  - Safe `DROP PARTITION` without touching unrelated manifests.
- **Limits and guardrails**
  - Document recommended partition counts (target: 10³–10⁴ active partitions).
  - Warn on high-cardinality keys and too-small target files.
  - Partitioning does not replace compaction or clustering.

### Also in 0.4

- Persistent `INSERT` and `COPY` append path (needed to feed partitions).
- Atomic manifest/promotion and crash recovery.
- Full backup/restore of catalog + parquet + manifests; restore drill.
- Compaction after writes/deletes; orphan-file cleanup.
- Performance baseline for ingestion, partitioned scans and concurrent sessions.

### Exit criteria

- Range/list partitioning works end-to-end through SQL and Flight ingestion.
- Query plans demonstrably read only matching partitions.
- A full backup restored on a clean host produces the same query results.
- No unbounded orphan files after repeated write/compaction/partition-drop
  cycles.

## Phase 0.5 — Connectors, profiling and query log

**Target:** 8–12 weeks after 0.4  
**Theme:** make loading data easy and make the database observable.

### Data-loading tools and connectors

First-class paths, in priority order:

1. **Python**
   - `mdtpdb` Python client with `pandas.DataFrame`, Polars `DataFrame` and
     `pyarrow.Table` ingestion over Arrow Flight.
   - Examples for pandas, Polars, PyArrow and plain Python iterators.
2. **CLI**
   - `mdtpdb load` / `mdtpdb query` / `mdtpdb status` for local and CI use.
3. **Airbyte**
   - Destination connector that batches records into Arrow and uses `do_put`.
4. **Kafka Connect**
   - Sink connector with schema handling, batching and at-least-once delivery.
5. **dbt**
   - Adapter or documented dbt-postgres profile; materializations limited to
     views/tables until write semantics are stable.
6. **JDBC/ODBC and BI**
   - JDBC metadata polish; ODBC decision after JDBC is stable.
7. **Arrow Flight ecosystem**
   - Documented `do_put` schema, batching, compression and error contract for
     custom producers.

Acceptance:

- end-to-end examples for pandas/Polars/PyArrow, Airbyte and Kafka;
- connector retries and partial-batch failure tests;
- no silent type coercion at ingestion; rejected rows are reported.

### Profiling and query log

Add a query log and lightweight profiling that are useful before they are
expensive.

- **Query log** (`mdp.query_log`; SQL naming is fixed by the `mdp_*` namespace):
  - query id, session id, user, database, schema, application/client;
  - start/end time, duration, status, SQLSTATE, error class;
  - rows returned, bytes read, bytes written, peak memory;
  - submitted SQL with **literal redaction**; optional full SQL behind a
    superuser setting;
  - plan summary and selected partitions/files;
  - retention, max rows/bytes, sampling and slow-query threshold.
- **Profiling**
  - phase breakdown: parse, rewrite, metadata lookup, execute, fetch;
  - DuckDB `EXPLAIN ANALYZE` / profiling capture on demand;
  - table and column statistics for UI and optimizer hints;
  - top queries by time, bytes, errors and concurrency;
  - optional OpenTelemetry spans alongside the SQL log.
- **Safety**
  - query log is access-controlled; no passwords or secrets;
  - redaction tests for literals, connection strings and tokens;
  - profiling overhead is bounded and can be disabled.

### Also in 0.5

- S3/object-store paths and retention for partitioned tables.
- Compaction automation and orphan cleanup.
- Basic audit trail for DDL/grants/backups.

### Exit criteria

- A user can load from pandas/Polars/PyArrow and at least one external tool.
- Query log survives restart and does not block query execution.
- Slow-query and top-query views work without scanning the full log.
- Literal/secret redaction is tested.
- Profiling can be enabled for one query/session without global overhead.

## Phase 0.6 — Data-tool compatibility and operations

**Target:** 8–12 weeks after 0.5  
**Theme:** make the project fit existing data workflows and be operable.

### Data tools

- dbt adapter certification: `view`, `table`, tests and incremental strategy
  where supported.
- SQLAlchemy dialect covering reflection, transactions and bulk inserts.
- JDBC metadata and DBeaver/DataGrip workflows: schemas, views, columns,
  procedures, DDL generation.
- BI tools: Metabase, Superset, Grafana SQL datasource, Tableau/Power BI
  connection guides.
- Airbyte/Kafka connectors promoted from experimental to supported.

### Operations and security

- Helm chart and Linux packages; rolling restart and rollback.
- Graceful drain; health/readiness; session supervision.
- OpenTelemetry traces for PG, Flight and session paths.
- OIDC/LDAP authentication; TLS rotation; row-level-security decision.
- Signed release artifacts, SBOM publication and upgrade checks.

### Exit criteria

- dbt and SQLAlchemy integration tests pass in CI.
- DBeaver/DataGrip DDL and data-editing smoke passes.
- A documented Helm deployment survives rolling restart.
- OIDC/LDAP is tested with a real provider.
- Release artifacts are signed or explicitly documented as unsigned.

## Phase 1.0 — Stable contract

**Target:** when 0.6 exit criteria are met, not date-driven.

- Freeze SQL surface, catalog schema and metadata APIs.
- SemVer/deprecation policy: old names and behaviours follow a documented
  window.
- Compatibility guarantees for psql/DBeaver/JDBC and the supported type matrix.
- Production installation, backup/restore and upgrade runbooks.
- Security review and signed release artifacts.
- Published performance/SLO targets for a single node.
- Clear support boundary: what is intentionally not PostgreSQL.

### Explicit non-goals for 1.0

- Full PostgreSQL OLTP, MVCC or PL/pgSQL.
- Multi-node distributed transactions or shared-nothing clustering.

## Cross-cutting workstreams

| Workstream | 0.3 | 0.4 | 0.5 | 0.6 | 1.0 |
|---|---|---|---|---|---|
| Types/SQL correctness | close matrix | partitioned scans | — | contract tests | contract |
| BI/client compatibility | DBeaver/psql/JDBC | — | JDBC metadata | dbt/SQLAlchemy/BI | guarantee |
| Partitioning | — | range/list + pruning | S3/compaction | lifecycle polish | contract |
| Data loading | — | append path | pandas/Polars/Airbyte/Kafka | certification | guarantee |
| Profiling/logging | — | plan stats | query log + profiling | tracing/audit | SLO |
| Durability | metadata smoke | full backup/restore | retention | rolling restart | runbooks |
| Security | scans/signing decision | partition isolation | audit | OIDC/LDAP/RLS | audit |
| Naming | name decision (TBD) | — | — | — | stable brand |

## Open decisions

1. **Name:** public project name is TBD; decide the shortlist, criteria and owner.
2. **Technical rename:** when do we rename `mdtpdb` package/image/env, if at
   all? Avoid a half-rename.
3. **Partitioning:** which first types — range/list only, or hash too?
4. **Target workload:** BI/analytics only, or moderate OLTP-style writes?
5. **Persistent DML:** append-only first, or copy-on-write updates/deletes?
6. **Transaction contract:** read-only snapshots or explicit unsupported?
7. **Distribution:** confirm single-node is the 1.0 boundary.
8. **PostgreSQL compatibility:** which clients/tools are contractual? psql,
   DBeaver, pgJDBC, SQLAlchemy, dbt?
9. **Security/compliance:** OIDC/LDAP and RLS required for 1.0 or after?
10. **riffq strategy:** keep maintaining a fork, or upstream the type/viewdef
    fixes and pin releases?

## Immediate next two weeks

1. Approve or edit this roadmap; assign owners.
2. Choose or explicitly defer the public name; write a naming brief with
   trademark/domain/package checks.
3. Create the type compatibility matrix and failing tests for the remaining
   types.
4. Decide and implement the transaction contract.
5. Add live CI for Windows built artifacts and Linux integration.
6. Write the partitioning design note: metadata model, pruning, write routing,
   compaction, DDL.
7. Sketch the query-log schema and redaction rules before adding profiling.

## Success metrics

- zero undocumented silent type conversions;
- DBeaver/psql/JDBC compatibility suite green on Linux and Windows;
- partition pruning is visible in EXPLAIN and IO counters;
- query log covers 100% of user queries with bounded overhead;
- restore-from-backup completed within the documented RTO;
- no data loss in crash/restart tests;
- ingestion and query performance tracked release-over-release;
- signed or checksummed artifacts with SBOM;
- upgrade from previous release tested automatically.
