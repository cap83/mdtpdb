# Project Roadmap

**Project name:** TBD — to be chosen  
**Status:** active, updated 2026-12-15 after `0.3.4`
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

## Release 0.3.0 — shipped (2026-12-12)

**Theme:** persistent DML, DBeaver workflows and the native-vs-permanent DML
boundary.

### Delivered in 0.3.0

- Asynchronous permanent `INSERT`/`UPDATE`/`DELETE`: validation, bounded
  parent-side queue, durable WAL, `WAIT`, idempotent operation ids.
- Per-file `UPDATE`/`DELETE` through `.dml-staging/<operation_id>/` and one
  manifest swap; unaffected parquet files are reused.
- Consecutive `INSERT` coalescing with a short window and configurable batch
  size.
- Superuser emergency WAL reset (`mdp_dml_wal_reset('RESET')`).
- Basic `CREATE TABLE name (columns)` for empty managed tables.
- DBeaver/JDBC fixes: transaction command tags, `$n` parameter binding,
  parameterized `Describe`, DDL create-then-write.
- Native DuckDB DML on TEMP tables is explicitly separated from the permanent
  queue; TEMP `RETURNING`/`ON CONFLICT` work again.
- Documentation: DML comparison, tested-client matrix (psql/JDBC mandatory,
  DBeaver the only tested UI), WAL recovery and load-test report.
- Validation: unit/integration tests plus a non-superuser load run (100k
  sequential rows, 80k parallel rows).
- Windows portable bundle and per-user/all-users installers built (unsigned at
  that release; self-signed signing shipped in 0.3.4). Public-CA signing and
  SBOM remain deferred.

### Carried forward from 0.3

| Item | Moved to | Reason |
|---|---|---|
| Shared write coordinator for DML, CTAS, Flight ingest and compaction | 0.4 | DML queue is still independent from compaction |
| Table lease / GC safety during long DML | 0.4 | Compaction can still race a rewrite |
| Automatic retry on manifest CAS failure | 0.4 | A concurrent manifest change can fail a DML job |
| Exactly-once applied ledger and orphan/staging cleanup | 0.4 | WAL replay is at-least-once in a narrow window |
| Full data backup/restore drill | 0.4 | Metadata-only backup is not enough |
| Public-name decision and broad rename | 0.6 | Name remains TBD; avoid a half-rename |
| Public-CA Windows installer signing, SBOM and automated upgrade | 0.6 | Self-signed signing shipped in 0.3.4; public CA and SBOM remain |
| DML throughput/latency program | 0.5 | See the dedicated 0.5 DML performance section |

## Release 0.3.1 — shipped (2026-12-13)

**Theme:** make DML operationally sane and add the missing maintenance
primitives.

### Delivered in 0.3.1

- `dml:` YAML block with `queue_size`, `insert_batch_jobs` and
  `insert_batch_wait_ms`; environment variables still override it.
- Production-oriented defaults: queue 10000, batch 64 jobs, coalescing window
  250 ms.
- Background compaction defers while permanent DML is queued/running
  (`compaction.defer_if_dml_pending`); status `deferred` is exposed.
- Fast `TRUNCATE TABLE` for managed tables: one empty parquet and manifest swap,
  no row scan.
- Superuser `DETACH TABLE <name> TO '<path>'`: unregister the table and move its
  folder outside every database location.
- Documentation: DML loading requires batched INSERTs; Arrow Flight is the
  normal bulk path; tested-client matrix clarified.
- Windows portable bundle/installers and Docker image for 0.3.1.

### Carried forward from 0.3.1

The 0.4/0.5/0.6 items from the 0.3 release record remain unchanged: shared
write coordinator and leases, CAS retry/exactly-once cleanup, full backup,
public name, and release engineering are still future work. DML performance
stays committed to 0.5.

## Release 0.3.2 — shipped (2026-12-14)

**Theme:** parallel DML, binary WAL, schema moves, query progress and
resource-safe client streaming.

### Delivered in 0.3.2

- Permanent DML: one ordered worker per table; different tables run in
  parallel under `dml.max_parallel_workers` (default 4).
- DML WAL binary v2 with compact payload and CRC32; optional group fsync with
  configurable window, record and byte limits. Old JSONL WAL is not read.
- `ALTER TABLE` / `ALTER VIEW ... SET SCHEMA`, managed folder moves and
  dependent-view updates.
- `mdp.active_queries.progress_percent` from DuckDB query progress.
- End-to-end lazy Arrow streaming through the PG frontend and riffq; large
  result sets no longer materialise before the first portal page.
- DBeaver/JDBC: transaction status, unnamed-portal lifetime, Describe schema
  cache, isolated fresh Flight sessions for repeated same-SQL scroll queries,
  and correct explicit Cancel behavior.
- Documentation and unit coverage updated (331 unit tests).

### Carried forward from 0.3.2

**0.4.0 remains reserved for the remaining partitioning and data-layout
work** (Phase 0.4 below). 0.3.3/0.3.4 shipped the partitioning MVP and
UPDATE/DELETE; the shared write coordinator/leases carried over from 0.3 and
the remaining layout work still belong to 0.4.0.

## Release 0.3.3 — shipped (2026-12-15)

**Theme:** experimental RANGE/LIST partitioning, including a supported
in-place conversion path for existing managed tables.

### Delivered in 0.3.3

- Catalog-managed RANGE/LIST partitions with explicit
  `ADD/DROP/DETACH/TRUNCATE PARTITION` and `mdp.table_partitions`.
- In-place conversion:
  `ALTER TABLE <name> PARTITION BY RANGE (<column>) INTERVAL '1 month'`.
- INSERT and Flight append routing with static partition pruning.
- DBeaver multi-window OOM fix: the second table's Describe uses a fresh Flight
  session; pgwire streams `max_rows=0` and caps finite portal fetches.
- Existing catalogs upgrade in place; no data is moved for unpartitioned tables.
- 339 unit tests; partitioning and DBeaver integration tests.

### Carried forward from 0.3.3

0.3.3 is the partitioning **MVP**. UPDATE/DELETE on partitioned tables shipped
in 0.3.4. 0.4.0 still owns the remaining partitioning and data-layout phase:
partition-key UPDATE/row movement, per-partition compaction, partition
overwrite, external Hive partitions, dynamic join pruning, shared write
coordinator/leases and backup/restore.

## Release 0.3.4 — shipped (2026-12-15)

**Theme:** partitioned DML, consistent TEMP/permanent resolution and signed
Windows installers.

### Delivered in 0.3.4

- Permanent `UPDATE`/`DELETE` on RANGE/LIST partitions with static pruning,
  per-partition rewrite, atomic multi-partition manifest swap and statistics.
- Consistent unqualified TEMP shadowing for SELECT/DML/DROP; qualified names
  target the catalog table.
- Permanent DML subqueries/`USING`, qualified target columns and
  comment-prefixed `WAIT` statements.
- Windows installers signed with an included self-signed code-signing
  certificate (public certificate published with the release).
- 339 unit tests plus the temp/permanent, DML, partition and DBeaver live
  suites.

### Carried forward from 0.3.4

Partition-key UPDATE (row movement), per-partition compaction, partition
overwrite, external Hive partitions, dynamic join pruning, shared
write coordinator/leases and full backup/restore remain in 0.4.0.

## Baseline after 0.3.0

What already works:

- PostgreSQL wire frontend, Arrow Flight ingestion and parquet-backed tables;
- catalog databases/schemas/tables/views, grants, roles and default privileges;
- per-session DuckDB processes, idle suspension, cancellation and resource
  requests;
- metadata service over ZeroMQ, dirty catalog persistence and lock diagnostics;
- `pg_catalog`/`information_schema` compatibility for psql/DBeaver/JDBC;
- `pg_get_viewdef()`, view columns, EXPLAIN and prepared statements;
- metadata-only backup, compaction, metrics and Windows/Docker packaging;
- patched riffq for the main DuckDB → PostgreSQL type mismatches;
- async permanent DML with WAL, queue, `WAIT`, INSERT batching, per-file
  `UPDATE`/`DELETE` and an emergency WAL reset;
- native DuckDB DML for TEMP tables, clearly separated from permanent DML.

Known gaps that block production use:

1. `BEGIN`/`COMMIT`/`ROLLBACK` are accepted but do not provide PostgreSQL
   transaction semantics.
2. Type compatibility still has ENUM native types, STRUCT/MAP representation,
   typed PostgreSQL arrays, and JSONB semantics open; JSON, UUID, `NULL` in
   `LIST`, BIT, TIMESTAMP_NS and TIMETZ are implemented.
3. Backup covers metadata, but full data backup/restore and restore drills are
   not complete.
4. DML reliability still has a narrow at-least-once window and no shared
   coordinator/lease with compaction and Flight ingest.
5. No upstream compatibility guarantee for riffq/DataFusion-driven catalog
   behaviour.
6. Release engineering is incomplete: self-signed (not publicly CA-signed)
   Windows installers, no reproducible/SBOM/signing policy, no automated
   upgrade test.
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

**Status:** shipped as `0.3.0` on 2026-12-12.
**Delivered:** persistent async DML, WAL reset, DBeaver/JDBC fixes, basic
`CREATE TABLE`, TEMP-vs-permanent DML documentation.
**Still open and moved out of 0.3:** full type matrix, public name, complete
release engineering; see the 0.3 release record above.

**Original target:** 4–6 weeks after 0.2.0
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
- Code-signing path chosen in 0.3.4: self-signed certificate with published
  public certificate; public-CA signing and a documented trust policy remain
  open.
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

**Target:** 6–10 weeks after 0.3.4
**Theme:** make large analytical tables predictable to store and scan.

**Already delivered in 0.3.3/0.3.4:** catalog-managed RANGE/LIST partitioning
with one key, explicit partitions, static pruning, INSERT/Flight append routing
and permanent UPDATE/DELETE. Phase 0.4 builds on that baseline.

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
  - Route incoming rows to the target partition (delivered for INSERT/Flight
    and UPDATE/DELETE that keep the partition key in 0.3.4).
  - Partition-key UPDATE/row movement between partitions.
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

- Shared write coordinator and table leases across DML, CTAS, Flight ingest and
  compaction; no GC of files used by an in-flight rewrite.
- Automatic retry on manifest CAS conflicts and an applied-operation ledger for
  exactly-once replay; staging/orphan cleanup after crashes.
- `COPY` append / higher-throughput ingestion path (needed to feed partitions).
- Atomic manifest/promotion and crash recovery.
- Full backup/restore of catalog + parquet + manifests; restore drill.
- Compaction after writes/deletes; orphan-file cleanup.
- Performance baseline for ingestion, partitioned scans and concurrent sessions.

### Exit criteria

- Range/list partitioning, UPDATE/DELETE and partition-key row movement work
  end-to-end through SQL and Flight ingestion.
- Query plans demonstrably read only matching partitions.
- A full backup restored on a clean host produces the same query results.
- No unbounded orphan files after repeated write/compaction/partition-drop
  cycles.

## Phase 0.5 — Connectors, profiling and query log

**Target:** 8–12 weeks after 0.4  
**Theme:** make loading data easy and make the database observable.

### DML performance (committed)

0.3 proved the correctness path, not the performance path. In 0.5 we will make
DML a first-class write path:

- **group commit WAL** so one `fsync` acknowledges a group of enqueued jobs;
- remove WAL compaction from the per-job hot path;
- measure and tune the INSERT coalescing window and batch limits for both
  sequential and parallel producers;
- client-side/pipelined submit examples so a single producer can form batches;
- a repeatable DML benchmark: sequential and 2/8/32 producer runs, ack
  p50/p95, rows/s, queue saturation, WAL sync count and crash-replay checks;
- publish before/after numbers on documented reference hardware. We will not
  promise absolute latency or throughput before that baseline exists, but DML
  performance is explicitly a 0.5 deliverable, not an open-ended aspiration.

Acceptance for this item:

- parallel producers no longer pay one fsync per job;
- sequential and parallel benchmark results are checked into docs;
- no regression in WAL durability or replay correctness;
- queue backpressure is bounded and observable.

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
- Public-CA signed release artifacts, SBOM publication and upgrade checks
  (self-signed Windows signing is already shipped).

### Exit criteria

- dbt and SQLAlchemy integration tests pass in CI.
- DBeaver/DataGrip DDL and data-editing smoke passes.
- A documented Helm deployment survives rolling restart.
- OIDC/LDAP is tested with a real provider.
- Release artifacts use a documented signing policy (public CA or explicit
  self-signed policy), publish SBOM and pass upgrade checks.

## Phase 1.0 — Stable contract

**Target:** when 0.6 exit criteria are met, not date-driven.

- Freeze SQL surface, catalog schema and metadata APIs.
- SemVer/deprecation policy: old names and behaviours follow a documented
  window.
- Compatibility guarantees for psql/DBeaver/JDBC and the supported type matrix.
- Production installation, backup/restore and upgrade runbooks.
- Security review and publicly trusted signed release artifacts.
- Published performance/SLO targets for a single node.
- Clear support boundary: what is intentionally not PostgreSQL.

### Explicit non-goals for 1.0

- Full PostgreSQL OLTP, MVCC or PL/pgSQL.
- Multi-node distributed transactions or shared-nothing clustering.

## After 1.0 — ansodp (codename)

After the 1.0 contract is frozen, the next product direction is to make MDTPDB
a **cluster node** in a new project with the codename **ansodp**. Work after
1.0 will focus on node identity and membership, routing, session placement,
distributed catalog/metadata synchronization, replication and failure
handling, and sharing the cluster data plane with other nodes. `ansodp` is the
codename of that follow-on project, not a public rename of MDTPDB; naming is
still a separate decision.

## Cross-cutting workstreams

| Workstream | 0.3 | 0.4 | 0.5 | 0.6 | 1.0 |
|---|---|---|---|---|---|
| Types/SQL correctness | close matrix | partitioned scans | — | contract tests | contract |
| BI/client compatibility | DBeaver/psql/JDBC | — | JDBC metadata | dbt/SQLAlchemy/BI | guarantee |
| Partitioning | range/list + UPDATE/DELETE (0.3.4) | compaction/lifecycle/row movement | S3/compaction | lifecycle polish | contract |
| Data loading | — | append path | pandas/Polars/Airbyte/Kafka | certification | guarantee |
| DML performance | correctness path | coordinator/leases | **group commit + benchmarks** | tuning | SLO |
| Profiling/logging | — | plan stats | query log + profiling | tracing/audit | SLO |
| Durability | metadata smoke | full backup/restore | retention | rolling restart | runbooks |
| Security | scans/self-signed signing | partition isolation | audit | OIDC/LDAP/RLS | audit |
| Naming | name decision (TBD) | — | — | — | stable brand |

## Open decisions

1. **Name:** public project name is TBD; decide the shortlist, criteria and owner.
2. **Technical rename:** when do we rename `mdtpdb` package/image/env, if at
   all? Avoid a half-rename.
3. **Partitioning:** RANGE/LIST one-key with static pruning and UPDATE/DELETE
   shipped in 0.3.4; decide the next step: partition-key row movement,
   hash/composite keys, dynamic pruning or lifecycle automation.
4. **Target workload:** BI/analytics only, or moderate OLTP-style writes?
5. **Persistent DML:** resolved in 0.3 as a copy-on-write per-file path;
   shared coordinator and performance tuning remain 0.4/0.5 work.
6. **Transaction contract:** resolved as an explicitly documented no-op for
   DBeaver/JDBC compatibility; no isolation or rollback.
7. **Distribution:** confirm single-node is the 1.0 boundary.
8. **PostgreSQL compatibility:** which clients/tools are contractual? psql,
   DBeaver, pgJDBC, SQLAlchemy, dbt?
9. **Security/compliance:** OIDC/LDAP and RLS required for 1.0 or after?
10. **riffq strategy:** keep maintaining a fork, or upstream the type/viewdef
    fixes and pin releases?

## Immediate next steps after 0.3.4

1. Finalize the 0.4 scope: per-partition compaction, retention automation,
   partition overwrite, partition-key UPDATE/row movement, external Hive
   partitions, dynamic join pruning and the shared write coordinator/leases.
2. Design and implement table leases, CAS retry/exactly-once cleanup and
   orphan/staging cleanup for DML/CTAS/Flight/compaction.
3. Add a full data backup/restore drill with a clean-host restore.
4. Add partition lifecycle automation and guardrails for active partition/file
   counts.
5. Add live CI for Windows built artifacts and Linux integration; decide
   public-CA signing and publish SBOM.
6. Run partition scan/ingestion benchmarks and capture the 0.4 baseline; keep
   the DML benchmark program for 0.5.

## Success metrics

- zero undocumented silent type conversions;
- DBeaver/psql/JDBC compatibility suite green on Linux and Windows;
- partition pruning is visible in EXPLAIN and IO counters;
- query log covers 100% of user queries with bounded overhead;
- restore-from-backup completed within the documented RTO;
- no data loss in crash/restart tests;
- ingestion and query performance tracked release-over-release;
- DML ack p50/p95 and rows/s tracked for sequential and parallel producers;
- signed or checksummed artifacts with SBOM;
- upgrade from previous release tested automatically.
