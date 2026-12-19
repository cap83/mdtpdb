# Project Roadmap

**Project name:** TBD — to be chosen  
**Status:** active, updated 2026-12-19 after `0.5.0`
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
  that release; self-signed signing shipped in 0.3.4).

### Carried forward from 0.3

| Item | Moved to | Reason |
|---|---|---|
| Shared write coordinator for DML, CTAS, Flight ingest and compaction | 0.5 | DML queue is still independent from compaction |
| Table lease / GC safety during long DML | 0.5 | Compaction can still race a rewrite |
| Automatic retry on manifest CAS failure | 0.5 | A concurrent manifest change can fail a DML job |
| Exactly-once applied ledger and orphan/staging cleanup | 0.5 | WAL replay is at-least-once in a narrow window |
| Full data backup/restore drill | 0.5 | Metadata-only backup is not enough |
| Public-name decision and broad rename | 0.6 | Name remains TBD; avoid a half-rename |
| Automated upgrade test | 0.6 | Release engineering is still incomplete |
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

The later items from the 0.3 release record remain future work: shared write
coordinator and leases, CAS retry/exactly-once cleanup, full backup, public
name, and release engineering. DML performance stays committed to 0.5.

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
UPDATE/DELETE; the shared write coordinator/leases moved to reliability work
in 0.5, while the critical partition lifecycle/compaction/safety work is 0.4.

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
in 0.3.4. Phase 0.4 covers the critical remainder: partition lifecycle
automation, per-partition compaction/cleanup, minimal partition write safety
and pruning visibility. Other partition ideas and the full reliability work
are tracked separately below.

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

Per-partition compaction, partition lifecycle automation and minimal partition
write safety are the critical 0.4 scope. Partition overwrite, external Hive,
dynamic join pruning and other partition ideas are deferred to Ideas; full
coordinator/leases and backup/restore move to 0.5.

## Release 0.5.0 — shipped (2026-12-19)

**Theme:** process-isolated execution, crash-recovery hardening, compressed and shared-memory ingestion, and complete DROP coverage.

### Delivered in 0.5.0

- Process-isolated gateways, catalog and metadata services, session workers, DML
  write scheduler/workers, streaming ingestion workers and compaction
  maintenance, with supervision and restart.
- Typed JSON process-boundary protocols, transactional catalog change log and
  published metadata read model; reader leases and snapshot pinning.
- Catalog schema 4 with a mandatory catalog-only pre-migration backup, format
  compatibility matrix, startup orphan sweep, backup manifest/restore drill and
  DML WAL observability.
- Idempotent Flight ingest/CTAS via `request_id`; `mdtpdb-client 0.5.0`;
  managed parquet compression policy (`snappy` default) and shared-memory
  ingestion for large batches.
- Windows Job Objects and optional Linux cgroup v2 containment, worker resource
  caps and a coordinator-wide admission queue.
- Complete DROP support for databases, schemas, users, views, tables, external
  tables and roles, with grant/default-privilege cleanup.
- Parameterized permanent DML with `WAIT` through the host and file-level
  UPDATE/DELETE prefilter.

### Open after 0.5.0

Close the release-to-release read/ingestion performance gap, add Flight
query-result compression, automate full restore/backup drills, add a journaled
cross-filesystem move path and continue the reliability work identified in the
stabilization report.

## Release 0.4.1 — shipped (2026-12-17)

**Theme:** storage durability hardening, journaled catalog moves and the
package-level refactor.

### Delivered in 0.4.1

- Durable `catalog_move` journal for schema moves and `DETACH`; final metadata
  commit removes the intent atomically and startup rolls back unfinished moves.
- Parquet files and parent directories are fsynced before manifest commit;
  destructive operations commit catalog changes before deleting old files.
- Catalog schema version 3; newer catalogs are rejected before migration.
- Cross-filesystem moves are rejected with an explicit error.
- Server, catalog and PostgreSQL protocol code moved into packages; DML executor,
  FileStore and compaction helpers extracted.
- Server depends on `mdtpdb-client 0.4.1`; storage contract caveat and reader
  pinning / metadata rollback vision drafts added.

### Open after 0.4.1

Reader leases/snapshot pinning, rollback of in-memory metadata after a failed
persist, DuckDB catalog backup/checkpoint drill, a journaled copy path for
cross-filesystem moves, and the remaining Phase 0.5 reliability work.

## Release 0.4.0 — shipped (2026-12-16)

**Theme:** partition lifecycle, per-partition compaction and write safety.

### Delivered in 0.4.0

- Declarative RANGE lifecycle: `ALTER TABLE ... SET PARTITION INTERVAL` and
  `SET PARTITION RETENTION`, automatic creation of missing DATE/TIMESTAMP
  buckets on ingest, retention pruning after ingest and during compaction.
- Per-partition compaction and cleanup for background and manual compaction,
  with a manifest CAS, preservation of concurrent writer files, grace-period
  GC and updated partition statistics.
- Per-partition leases between DML, compaction, retention and partition DDL;
  leased partitions are not pruned and cannot be dropped/detached/truncated.
- Visibility: `mdp.table_partitions` shows interval/retention policy;
  `mdp.compaction_tables`/`compaction_files` include partition files; `EXPLAIN`
  appends a `partition_pruning` row with selected partitions and files.
- DBeaver `Show all databases`: `pg_database` queries are answered from the
  live catalog snapshot, including unqualified queries.
- 347 unit tests, 8 targeted live tests and a 1B-row benchmark (36.3 GB,
  60 monthly partitions, ~18.4 min CTAS + repartition; see `doc/benchmark.md`).

### Carried forward from 0.4.0

Phase 0.5 focuses on reliability, performance and storage: full backup/restore,
shared write coordinator/leases, exactly-once cleanup and crash recovery,
DML/ingestion/query benchmarks, compaction/storage tuning. HASH/composite
partitions, external Hive, partition overwrite, dynamic join pruning and other
ideas remain in the Ideas section; the unique-index/UPSERT design is a separate
future candidate.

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
6. Release engineering is incomplete: Windows installers use a self-signed
   certificate (manual trust), no reproducible-build policy and no automated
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
- Code-signing path chosen in 0.3.4: self-signed certificate with a published
  public certificate and documented trust instructions.
- Add a vulnerability/secret scan to CI.

### Exit criteria

- Every supported type has a documented OID and round-trip test.
- No silent `NULL`/truncation for supported types.
- DBeaver/psql/JDBC smoke workflows pass against the built artifact.
- Transaction behaviour is explicit and documented.
- The public-name decision is recorded, or explicitly deferred with an owner.
- CI is green on Linux and Windows.

## Phase 0.4 — Partitioning completion (shipped in 0.4.0)

**Status:** shipped in 0.4.0; the critical scope below is complete.

**Theme:** make existing RANGE/LIST partitioning safe and operable.

**Already delivered:** catalog-managed RANGE/LIST with one key, explicit
partitions, static pruning, INSERT/Flight routing and permanent UPDATE/DELETE.

### Critical scope

- **Partition lifecycle automation**
  - auto-create future RANGE partitions from a declared interval policy
    (day/month/year; explicit partitions remain supported);
  - retention by age or partition bounds and safe partition drop;
  - guardrails/warnings for active partition/file counts and too-small files.
- **Per-partition compaction and cleanup**
  - merge small files inside a partition to a target size;
  - remove files made obsolete by UPDATE/DELETE/compaction; no full-table scan;
  - orphan/staging cleanup after crashes.
- **Partition write safety**
  - minimal table/partition coordination (lease or equivalent) between DML,
    Flight ingest, compaction and partition DDL;
  - CAS retries and crash-safe manifest promotion; never GC files used by an
    in-flight rewrite.
- **Partition visibility**
  - EXPLAIN/diagnostics show selected partitions/files; static pruning remains
    covered by regression tests.

### Exit criteria

- New time ranges are created automatically and old partitions can be retired
  by policy.
- Repeated write/update/delete/compaction stabilizes file counts and leaves no
  unbounded orphan files.
- Concurrent DML/Flight ingest/compaction and crash-recovery tests pass.
- RANGE/LIST, UPDATE/DELETE and static pruning remain tested.

**Deferred to Ideas / Phase 0.5:** HASH or composite partitions, external Hive
partitions, partition overwrite, dynamic join pruning, backfill/repartition,
streaming/COPY ingestion, the global write coordinator and full backup/restore.

## Phase 0.5 — Reliability, performance and storage

**Target:** after 0.4.

**Theme:** make the system trustworthy under failure/load and efficient to store.

### Reliability

- Full backup/restore of catalog + parquet + manifests, with a clean-host
  restore drill and documented RPO/RTO.
- Shared write coordinator and table leases across DML, CTAS, Flight ingest,
  compaction and partition DDL; no GC of files used by an in-flight rewrite.
- CAS retry, applied-operation ledger/exactly-once replay, staging/orphan
  cleanup and crash recovery.
- Concurrency/fault-injection tests and recovery diagnostics.

### Performance

- DML performance: group-commit WAL, INSERT coalescing tuning, sequential and
  parallel producer benchmarks (ack p50/p95, rows/s, WAL syncs, crash replay).
- Ingestion performance: streaming/micro-batch `do_put`, `COPY` append,
  backpressure and bounded memory.
- Flight transfer compression: client 0.4.1 supports optional Arrow IPC
  compression (`lz4`/`zstd`) for `put()`. Remaining work: server-to-client
  response compression, benchmarks (throughput vs CPU), and evaluation of
  gRPC transport compression. PyArrow's `FlightServerBase` does not expose
  generic gRPC options in 24.0.0, so transport-level compression may require a
  custom transport or upstream support.
- Query performance: partition pruning/EXPLAIN, partitioned scan/aggregation
  benchmarks, query timeouts and session limits.

### Storage

- Compaction tuning, target file sizes, clustering/sorting for better zone maps,
  compression and layout.
- S3/object-store paths and storage tiering when needed.
- Orphan cleanup and storage accounting.

### Exit criteria

- A full restore on a clean host returns identical results.
- Concurrent writes/compaction/DDL do not lose updates or produce unbounded
  orphan files.
- DML, ingestion and partitioned-scan benchmarks are checked in for documented
  reference hardware.
- Storage/file-count targets and bounded ingestion memory are demonstrated.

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

### Operations and security

- Helm chart and Linux packages; rolling restart and rollback.
- Graceful drain; health/readiness; session supervision.
- OpenTelemetry traces for PG, Flight and session paths.
- OIDC/LDAP authentication; TLS rotation; row-level-security decision.
- Documented release signing policy and automated upgrade checks
  (self-signed Windows signing is already shipped).
- Basic audit trail for DDL, grants and backups.

### Exit criteria

- dbt and SQLAlchemy integration tests pass in CI.
- DBeaver/DataGrip DDL and data-editing smoke passes.
- A documented Helm deployment survives rolling restart.
- OIDC/LDAP is tested with a real provider.
- Release artifacts use the documented self-signed signing policy and pass
  upgrade checks.

## Phase 1.0 — Stable contract

**Target:** when 0.6 exit criteria are met, not date-driven.

- Freeze SQL surface, catalog schema and metadata APIs.
- SemVer/deprecation policy: old names and behaviours follow a documented
  window.
- Compatibility guarantees for psql/DBeaver/JDBC and the supported type matrix.
- Production installation, backup/restore and upgrade runbooks.
- Security review and documented release signing policy.
- Published performance/SLO targets for a single node.
- Clear support boundary: what is intentionally not PostgreSQL.

### Explicit non-goals for 1.0

- Full PostgreSQL OLTP, MVCC or PL/pgSQL.
- Multi-node distributed transactions or shared-nothing clustering.

## After 1.0 — two product forks

After the 1.0 contract is frozen, two long-term product directions are open.
They are not mutually exclusive and are not commitments yet.

### 1. Time-series / metrics competitor

Develop MDTPDB as a high-volume time-series and metrics store: time-based RANGE
partitioning, retention and rollup/downsampling policies, label-aware
filtering/indexes, high-throughput streaming ingestion, SQL analytics and,
where required, Prometheus remote-write/OTLP/PromQL compatibility. A separate
metrics requirements and planning set exists outside this roadmap; promote
specific items only after benchmarks and a concrete product decision.

### 2. Agent-native platform (ansodp) — distant vision

`ansodp` is envisioned as a set of specialized agents that use MDTPDB nodes as
their data substrate: storage-optimization agents manage layout, compaction and
retention, while distributed query agents plan and execute queries across the
cluster. MDTPDB itself should become maximally convenient to control. Flight
would be the primary agent API: catalog/table/partition discovery, schema and
statistics, queries and materialization, streaming ingest, data management,
compaction and health, cluster placement, stable typed actions,
permissions/audit and safe idempotent operations. Cluster work also includes
node identity and membership, routing, session placement, distributed
catalog/metadata synchronization, replication and failure handling.

This is a **distant vision**, not near-term work. `ansodp` is the codename of
the follow-on agent platform, not a public rename of MDTPDB; naming is still a
separate decision.

## Ideas / cloud of thoughts (not committed)

Candidate directions live outside the current release sequence. They are not
promises; promote an item only when a concrete scenario requires it.

### Partitioning
- HASH partitioning and composite partition keys. HASH is useful for
  high-cardinality sharding; LIST/RANGE cover most current scenarios.
- External Hive-style partitions.
- Partition overwrite / atomic full-partition refresh.
- Dynamic join pruning.
- Backfill/repartition with online/offline modes.

### Data loading and integrations
- Python client for pandas/Polars/PyArrow and CLI loader
  (`mdtpdb load/query/status`).
- Airbyte and Kafka Connect destinations.
- Documented Arrow Flight producer contract (schema, batching, compression,
  errors) and connector ecosystem.

### Observability
- Query log (`mdp.query_log`) with redaction and retention.
- Lightweight profiling, top/slow-query views and OpenTelemetry traces.
- `EXPLAIN READABLE` (opt-in): convert DuckDB's `EXPLAIN (FORMAT JSON)`
  physical plan into an indented tree and render selected partitions/files
  inline; keep standard `EXPLAIN` unchanged.

### Unique index and UPSERT (post-0.4 candidate)
- One classic unique index for point lookup, uniqueness enforcement and
  UPSERT/ON CONFLICT.
- Requires a design for sidecar index storage, cross-file/partition
  uniqueness, atomic coupling to manifests, concurrent writers, UPDATE/DELETE/
  Flight ingest behavior, crash recovery, compaction/GC and index backfill.
- Goal: fast point lookup and idempotent upsert; schedule only after the
  reliability/performance/storage work, subject to a dedicated design.

## Cross-cutting workstreams

| Workstream | 0.3 | 0.4 | 0.5 | 0.6 | 1.0 |
|---|---|---|---|---|---|
| Types/SQL correctness | close matrix | partitioned scans | — | contract tests | contract |
| BI/client compatibility | DBeaver/psql/JDBC | — | JDBC metadata | dbt/SQLAlchemy/BI | guarantee |
| Partitioning | range/list + UPDATE/DELETE (0.3.4) | compaction/lifecycle/safety | storage optimization | — | contract |
| Data loading | — | partition append | streaming/COPY performance | Python/CLI/connectors (ideas) | guarantee |
| DML performance | correctness path | minimal partition safety | **group commit + benchmarks** | tuning | SLO |
| Profiling/logging | — | partition pruning diagnostics | benchmarks/EXPLAIN | query log/profiling (ideas) | SLO |
| Durability | metadata smoke | compaction/lifecycle safety | full backup/restore | rolling restart | runbooks |
| Security | scans/self-signed signing | partition isolation | audit | OIDC/LDAP/RLS | audit |
| Naming | name decision (TBD) | — | — | — | stable brand |

## Open decisions

1. **Name:** public project name is TBD; decide the shortlist, criteria and owner.
2. **Technical rename:** when do we rename `mdtpdb` package/image/env, if at
   all? Avoid a half-rename.
3. **Partitioning:** 0.4.0 shipped lifecycle, per-partition compaction/leases
   and pruning diagnostics for RANGE/LIST. HASH, composite keys, Hive,
   partition overwrite and dynamic pruning remain ideas until a concrete
   scenario needs them.
4. **Target workload:** BI/analytics only, or moderate OLTP-style writes?
5. **Persistent DML:** resolved in 0.3 as a copy-on-write per-file path;
   shared coordinator and performance tuning belong to the 0.5 reliability
   and performance work.
6. **Transaction contract:** resolved as an explicitly documented no-op for
   DBeaver/JDBC compatibility; no isolation or rollback.
7. **Distribution:** confirm single-node is the 1.0 boundary.
8. **PostgreSQL compatibility:** which clients/tools are contractual? psql,
   DBeaver, pgJDBC, SQLAlchemy, dbt?
9. **Security/compliance:** OIDC/LDAP and RLS required for 1.0 or after?
10. **riffq strategy:** keep maintaining a fork, or upstream the type/viewdef
    fixes and pin releases?

## Immediate next steps after 0.5.0

1. Close the read and ingestion performance gap against 0.4.1, test compression
   on representative data, and add Flight query-result compression.
2. Automate full restore/backup drills and finish the remaining crash-recovery
   and cross-filesystem move work.
3. Design the unique-index/UPSERT idea separately; decide scheduling only after
   reliability/performance/storage work.
4. Keep the Ideas backlog triaged; promote items only for concrete scenarios.

## Success metrics

- zero undocumented silent type conversions;
- DBeaver/psql/JDBC compatibility suite green on Linux and Windows;
- partition pruning is visible in EXPLAIN and IO counters;
- query log covers 100% of user queries with bounded overhead;
- restore-from-backup completed within the documented RTO;
- no data loss in crash/restart tests;
- ingestion and query performance tracked release-over-release;
- DML ack p50/p95 and rows/s tracked for sequential and parallel producers;
- signed or checksummed artifacts;
- upgrade from previous release tested automatically.
