# Project Roadmap

**Project name:** ModiTopDB  
**Status:** active beta, updated 2026-12-29 after `0.7.7`

> `0.7.0` delivered the SQL query log with retention, `ALTER TABLE ... REORDER BY`
> and DML control-plane timeout hardening. `0.7.1` fixed Flight SQL JDBC
> prepared-statement parameter schemas. `0.7.2` completed the DuckDB 1.5.4 type
> contract and the PostgreSQL type/DDL compatibility layer. `0.7.3` closed
> client type gaps (Python pandas, SQLAlchemy/Superset reflection) and added
> extended-type array support and per-client behavior documentation. `0.7.4`
> added benchmark documentation/tooling, updated the product display name and
> cleaned official documentation. `0.7.5` added a single-database full backup
> command, single-database metadata snapshots and offline cross-host restore
> support. `0.7.6` added asynchronous catalog replication, read-only replicas,
> manual promotion and the MooseFS-backed HA runbook. `0.7.7` added cancellation
> of queued/running permanent DML jobs and refreshed the HA architecture
> documentation. The ansodp API remains a subsequent `0.7.x` milestone; `0.8`
> remains reserved for the broader Backup API and operations sufficiency review.
**Goal:** a production-usable analytical database with a single-writer primary,
optional asynchronous read-only replicas, a PostgreSQL frontend, parquet storage
and DuckDB execution.

This is a product/engineering roadmap, not a promise of dates. The order matters
more than the version numbers. Delivered changes are recorded in
[CHANGELOG.md](CHANGELOG.md) and in the GitHub Releases, not duplicated here.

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
  configuration are allowed between beta releases.
- `1.0` is the point where the supported SQL surface, catalog schema, metadata,
  backup, ansodp and profiling contracts are frozen and a deprecation policy
  starts.
- Items in the cloud of thoughts are not commitments. A concrete scenario and
  an explicit release decision are required before any of them is promoted.

## Principles

1. **No silent data loss or silent wrong answers.** An unsupported conversion
   must fail explicitly or return a documented lossy representation.
2. **PostgreSQL compatibility is a product surface.** psql, DBeaver, JDBC and
   BI tools are first-class clients; we test their real workflows.
3. **Parquet + DuckDB is the architecture.** We do not build a PostgreSQL
   storage engine or a full OLTP engine.
4. **Single-writer first.** Async read-only replicas with manual failover are
   supported; multi-master, automatic failover, quorum and other broader
   distribution remain post-1.0 decisions unless a concrete requirement changes
   that.
5. **Every data feature needs backup, restore and crash tests.**
6. **Explicit unsupported > fake supported.** No no-op transactions or
   silently truncated values.

## Release plan 0.6–1.0

### 0.6.x — Tooling support (may be split into several releases)

**Theme:** make MDTPDB usable from the tools teams already use. This is a
series of `0.6.x` releases: each tool slice can ship independently once its
contract tests pass; not all tooling has to wait for one `0.6.0`.

**Scope**

- **dbt adapter certification:** `view`, `table`, tests and incremental
  strategy where supported; clear documentation of the transaction and
  materialisation boundaries.
- **SQLAlchemy dialect:** reflection, connection/session behavior, bulk inserts
  and a documented scope for transactions.
- **JDBC metadata and DBeaver/DataGrip workflows:** schemas, views, columns,
  procedures, metadata queries and DDL generation.
- **BI tools:** Metabase, Superset, Grafana SQL datasource and connection
  guides for Tableau/Power BI.
- A tool may be certified for a documented subset; unsupported behavior must
  be explicit, not emulated.

**Exit criteria**

- dbt and SQLAlchemy integration tests pass in CI.
- DBeaver/DataGrip DDL and data-editing smoke passes.
- Each shipped BI/tool slice has a tested connection guide and known
  limitations.
- Tool-facing contracts and compatibility caveats are documented before the
  slice is released.

### 0.7 — ansodp API

**Theme:** expose the programmatic API that the `ansodp` agent platform will
need, without claiming that the agent platform itself is delivered.

**Scope**

- Versioned, typed agent-facing API over Arrow Flight for:
  - catalog, database, schema, table and partition discovery;
  - schema, statistics, file/partition layout and health;
  - queries and result materialisation;
  - streaming ingest and CTAS with request identity;
  - data management, compaction, retention and maintenance;
  - typed actions, job/status discovery and safe idempotent operations;
  - authentication, authorization and audit hooks.
- A stable capability-discovery/versioning contract so agents can negotiate
  supported operations.
- Design the cluster membership/placement portion of the API; implementing a
  cluster remains post-1.0 work.
- `ansodp` itself remains a follow-on platform; 0.7 delivers its API contract,
  not a complete agent platform.

**Exit criteria**

- API reference and version/capability discovery are documented.
- Typed actions, idempotency, permission checks and error mapping have
  contract tests.
- An end-to-end agent-style workflow (discover, query, ingest, inspect,
  maintain) passes against the API.
- The API boundary for cluster work is explicit about what is only a future
  contract.

### 0.8 — Backup API and operations sufficiency review

**Theme:** make backup a first-class API and take an inventory of whether the
operation surface is complete.

**Scope**

- **Backup API:** versioned, idempotent API for catalog + manifests + managed
  parquet snapshots; creation, verification, status/cancellation and
  point-in-time/backup identity; checksums, target locations and audit.
- Define the restore contract and prerequisites. If clean-host restore
  automation or a restore drill is still missing, record it explicitly as a
  gap rather than presenting it as covered.
- **Operations sufficiency review:** inventory backup/restore, compaction,
  retention, DML, DDL, session, maintenance and monitoring operations; publish
  a matrix of what is supported, what is missing and what is only manual.
- Prioritise the identified gaps; 0.8 is not a promise to implement every
  missing operation.

**Exit criteria**

- Backup API is documented and covered by contract/integration tests.
- A backup can be created, inspected and verified through the API with defined
  error semantics.
- The operations sufficiency review is published and converted into a
  prioritised gap list.
- No unsupported restore claim is made; gaps remain visible in the cloud of
  thoughts or in the next release plan.

### 0.9 — Profiling

**Theme:** make query behavior observable without guessing.

**Scope**

- Query-level profiling model: elapsed time, CPU, memory, I/O, rows, spill,
  planning/execution breakdown and partition/file selection where available.
- Query history/query log with redaction, retention and bounded overhead.
- Top-N/slow-query and recent-error views; correlation across PostgreSQL,
  Flight and session paths.
- Opt-in `EXPLAIN READABLE` rendering of DuckDB's physical plan with selected
  partitions/files; standard `EXPLAIN` remains unchanged.
- Profiling APIs/views should be stable enough to become part of the 1.0
  contract.

**Exit criteria**

- Representative sequential, parallel and partitioned workloads expose
  profile data.
- Query log covers the documented query surface with configurable retention
  and redaction.
- Profiling overhead is measured and bounded; opt-in features are clearly
  separated from defaults.
- Profiling views/functions have tests and documentation.

### 1.0 — Freeze all contracts

**Theme:** make the 0.6–0.9 surfaces contractual.

**Freeze checklist**

- SQL surface, supported type matrix and documented compatibility caveats.
- Catalog schema, on-disk layout, metadata API and catalog migration policy.
- Backup API and restore contract.
- ansodp API and capability/versioning contract.
- Profiling/query-log APIs and views.
- Configuration, packaging, signing and error-code contracts.
- SemVer/deprecation policy and support boundaries.
- Production installation, backup/restore, upgrade and recovery runbooks.
- Security/audit boundary and release-signing policy.

**Exit criteria**

- All listed contracts are documented and versioned.
- Contract tests cover client/tool compatibility and failure behavior.
- Deprecated behavior has a documented window.
- There are no open contract-changing items without an explicit post-1.0
  decision.
- The support boundary and non-goals are explicit.

### Explicit non-goals for 1.0

- Full PostgreSQL OLTP, MVCC or PL/pgSQL.
- Multi-node distributed transactions or shared-nothing clustering.
- A production `ansodp` agent platform and cluster implementation; only its
  API contract is in 0.7.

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

### 2. Agent-native platform (ansodp)

The 0.7 API is the foundation. After 1.0, `ansodp` can become a set of
specialized agents that use MDTPDB nodes as their data substrate:
storage-optimization agents manage layout, compaction and retention, while
distributed query agents plan and execute queries across the cluster. Cluster
work also includes node identity and membership, routing, session placement,
distributed catalog/metadata synchronization, replication and failure handling.

`ansodp` is a codename, not a public rename of MDTPDB; naming is still a
separate decision.

## Ideas / cloud of thoughts (not committed)

Directions outside the current release sequence. They are not promises; promote
an item only when a concrete scenario requires it and the release plan has room
for it.

### Unfinished commitments from before 0.5.0

These items appeared in earlier roadmaps and were not completed by 0.5. They
are moved here intentionally; none is a current release commitment.

- Full clean-host backup/restore drill automation, documented RPO/RTO and
  restore verification beyond the current backup contract; this remains
  separate from the 0.8 backup API and operations review.
- Closing the 0.4.1 → 0.5 read/ingestion performance gap, representative
  compression benchmarks and Flight query-result compression.
- Journaled cross-filesystem move path.
- Remaining reliability work from the stabilization report that is not covered
  by the current ownership, leasing and recovery model.
- Query timeouts and any further session/resource controls not already
  delivered.
- S3/object-store paths, storage tiering, compaction tuning and clustering/
  sorting for better zone maps.
- Completing the DuckDB → PostgreSQL type matrix: ENUM native types,
  STRUCT/MAP representation, typed PostgreSQL arrays, JSONB semantics and a
  generated compatibility matrix.
- Public project-name decision and rename; automated upgrade tests,
  reproducible-build policy and the remaining release-engineering backlog.
- DML/ingestion/query performance programs and published SLO targets.

### Operations, security and release engineering

- Helm chart and Linux packages beyond the current tarball; rolling restart
  and rollback.
- Graceful drain, health/readiness and session supervision improvements.
- OIDC/LDAP authentication, TLS rotation and a row-level-security decision.
- Audit trail for DDL, grants and backups; documented security review.
- OpenTelemetry traces for PostgreSQL, Flight and session paths.
- Reproducible builds, vulnerability/secret scanning and a formal signing
  policy.

### Partitioning

- HASH partitioning and composite partition keys.
- External Hive-style partitions.
- Partition overwrite / atomic full-partition refresh.
- Dynamic join pruning.
- Backfill/repartition with online/offline modes.

### Data loading and integrations

- CLI loader (`mdtpdb load/query/status`) and higher-level Python helpers for
  pandas/Polars/PyArrow workflows.
- Airbyte and Kafka Connect destinations.
- Documented Arrow Flight producer contract (schema, batching, compression,
  errors) and a connector ecosystem.

### Observability

- Additional profiling/tracing workflows beyond the 0.9 contract, including
  span correlation and long-term trace storage.
- `mdp.query_log` extensions that are not required by 0.9 (additional filters,
  export and retention policies).
- `EXPLAIN READABLE` extensions beyond the 0.9 opt-in scope.

### Unique index and UPSERT

- One classic unique index for point lookup, uniqueness enforcement and
  UPSERT/ON CONFLICT.
- Requires a design for sidecar index storage, uniqueness across files and
  partitions, atomic coupling to manifests, concurrent writers, behavior across
  UPDATE/DELETE/Flight ingest, crash recovery, compaction/GC and index
  backfill.
- Schedule only after a dedicated design and a concrete workload.

## Cross-cutting workstreams

| Workstream | 0.6 | 0.7 | 0.8 | 0.9 | 1.0 |
|---|---|---|---|---|---|
| Tooling / BI | dbt, SQLAlchemy, JDBC, BI slices | — | — | — | tool support contract |
| ansodp API | — | typed agent API | — | — | API contract frozen |
| Backup / operations | — | — | backup API + operations review | — | runbooks and contract |
| Profiling | — | — | — | query profiling and query log | profiling contract |
| Contracts | tool contracts | ansodp contract | backup contract | profiling contract | all contracts frozen |

## Open decisions

1. **Name:** public product name is `ModiTopDB`; prepare naming/positioning materials.
2. **Technical rename:** when to rename `mdtpdb` package/image/env, if at all.
   Do not perform a half-rename.
3. **Target workload:** BI/analytics first, or moderate OLTP-style writes too?
4. **Distribution:** confirm a single-writer primary with async read-only
   replicas as the 1.0 boundary.
5. **Security/compliance:** are OIDC/LDAP, RLS and audit required for 1.0, or
   stay in the cloud of thoughts?
6. **Backup destinations/RPO/RTO:** what is required for the 0.8 API and what
   remains a later operations project?
7. **SQLAlchemy/dbt scope:** which subset of transactions, reflection and
   incremental strategies is contractual?
8. **riffq strategy:** keep the fork and pin releases, or upstream the
   type/viewdef fixes?

## Immediate next steps after 0.7.7

1. Complete the 0.7.x ansodp API surface and capability/versioning model.
2. Draft the 0.8 backup API and operations sufficiency matrix.
3. Keep the cloud of thoughts triaged; do not promote pre-0.5 promises back into
   the release plan without an explicit decision.

## Success metrics

- tooling integration tests pass in CI and unsupported behavior is explicit;
- ansodp API contract tests and capability discovery are green;
- backup API tests pass and the operations sufficiency review is published;
- profiling overhead is bounded and query history/query log coverage is
  documented;
- the 1.0 contract freeze checklist is complete;
- zero undocumented silent type conversions;
- no data loss in crash/restart tests;
- signed or checksummed artifacts;
- performance and compatibility changes are tracked release-over-release.
