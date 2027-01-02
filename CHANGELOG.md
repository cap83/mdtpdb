# Changelog

Notable changes in each released version. The same notes are published on the
[GitHub Releases](https://github.com/cap83/mdtpdb/releases) page.

## [0.9.3] — 2027-01-02

Patch release introducing lockstep server/client versioning. Server and
`mdtpdb-client` are both 0.9.3; optional integration packages remain
independently versioned.

- `mdtpdb-client` now always uses the server version. The server package pins
  `mdtpdb-client==0.9.3`; server tags build, validate and publish the matching
  client to PyPI. Separate `client-v*` tags are no longer required.
- Published the static project site with a latest-release download section,
  search-engine discovery files, sitemap and verification files.
- No server API or on-disk format changes.

## [0.9.2] — 2026-12-31

Patch release with CI/test fixes, the Linux session-worker shutdown race fix,
manual compaction availability when background runs are disabled, and
documentation/tooling cleanup. Server is 0.9.2; `mdtpdb-client` remains 0.7.3.

- Added an English version of the storage compatibility and durability
  contract; the English documentation indexes now link it, while the Russian
  version remains in the Russian docs index. Both versions were reduced to the
  current operation matrix; draft markers and historical audit sections were
  removed.
- Refreshed the ADR set: marked the process/catalog/data-write decisions
  accepted (partially implemented), removed obsolete implementation plans and
  open questions, and made the architecture document the current implementation
  reference.
- Moved the client type behavior link from the top-level documentation index to
  the tool compatibility page.
- Added an English translation of the internal developer operation-path map and
  linked it from the English and Russian architecture documents; it remains
  outside the public documentation index.
- Reorganized `tools/`: only administrator scripts remain; benchmark,
  stabilization, Power BI and developer test utilities moved under `testing/`.
  Updated documentation, CI, Docker and ignore-file references.
- Fixed full-suite CI collection by giving colliding unit test modules unique
  names, and updated the Power BI manifest test after the tooling move.
- Fixed a Linux-only session-worker startup race: the profiler queue now stays
  alive until the child process has stopped, so closing a session immediately
  after login no longer fails with a `SemLock` `FileNotFoundError`.
- Skipped the self-started catalog replication test in the external-server SQL
  step and included it in the self-started integration CI step.
- Restored manual compaction when `compaction.enabled` is false: the compaction
  service is available for writable servers even though the background worker
  does not run.

## [0.9.1] — 2026-12-31

Patch release fixing DuckDB import crash atomicity, refreshing the storage
durability contract and updating the README status note. Server is 0.9.1;
`mdtpdb-client` remains 0.7.3.

- `mdp_import_duckdb()` now registers the new database, its schemas and all
  tables in one catalog commit. A failure before commit leaves no partially
  registered database; an exception after commit keeps the exported files.
- Refreshed the storage compatibility/durability contract: corrected stale
  audit status text, added operation rows for REORDER, partition DDL, WAL
  reset and query logs, and documented the atomic import path.
- README now states that all functionality is implemented and final review,
  testing and documentation cleanup are in progress; added the storage
  compatibility contract to the documentation indexes.

## [0.9.0] — 2026-12-31

Minor release delivering the profiling/observability foundation, typed Flight API
v1 versioning, PostgreSQL-style EXPLAIN and the DML COPY improvements begun in
0.8.1. Server is 0.9.0; `mdtpdb-client` remains 0.7.3.

- `EXPLAIN` over permanent `INSERT`/`UPDATE`/`DELETE` now returns an explicit
  async-DML error instead of the temporary-table-only message; DML worker
  operator plans are captured in query profiles and available through
  `mdp.query_profile_plan_nodes`.
- Expanded profiling with DuckDB resource fields (CPU, peak memory, spill,
  read/write bytes, rows scanned), operator plan nodes for slow/all queries,
  selected partitions/files, DML queue wait and local PostgreSQL gateway
  profiles. Added a dedicated `profiling` configuration section (sampling,
  thresholds, plan mode, retention) and Prometheus profile/drop metrics;
  compaction runs now expose `scan_ms`/`merge_ms`/`commit_ms`.
- Added the first profiling slice: bounded `profile-*.jsonl` query profiles with
  session, CTAS and DML stage timings, rows/bytes and DML `operation_id`
  correlation, exposed through superuser-only `mdp.query_profiles` and
  `mdp.query_profile_stages`; added `mdp.slow_queries` and
  `mdp.recent_errors`. Query log config controls retention and redaction.
- Permanent `UPDATE` and `DELETE` now write rewritten parquet files directly
  through DuckDB `COPY` (including the empty replacement file for a full
  delete) instead of converting the rewritten table to Arrow and writing it
  with PyArrow. Staging, file prefiltering, per-file affected-row checks and
  manifest replacement semantics are unchanged.

## [0.8.1] — 2026-12-30

Patch release adding public Flight API v1 versioning, PostgreSQL-style EXPLAIN,
suspended-result diagnostics and direct COPY DML INSERT. Server is 0.8.1;
`mdtpdb-client` remains 0.7.3.

- Added independent versioning for the typed MDTP Flight API. The current
  protobuf package `mdtpdb.flight` is the v1 contract; `GetServerInfo` and
  `mdp.server_info` now report `api_version="v1"`, `api_major=1` and
  `supported_api_versions=["v1"]`, while `server_version` remains the MDTPDB
  server version. v1 remains beta until 1.0; incompatible changes after 1.0
  require a new major API version.
- `EXPLAIN` now returns PostgreSQL-style output by default: one `QUERY PLAN`
  text column with a `->` plan tree, `ANALYZE` timing and partition-pruning
  details. The new per-session `is_duckdb_explain` option (default `false`)
  returns the raw DuckDB `explain_key`/`explain_value` output when set to
  `true`; it can be set through PostgreSQL `SET is_duckdb_explain` or
  `mdp_set_setting` and is restored after a session-worker restart.
  Allowlisted session settings set via `PRAGMA`, including
  `PRAGMA explain_output='ALL'`, are also remembered and restored after a
  worker restart. Explicit DuckDB `FORMAT` options remain available.
- `mdp.active_queries` now exposes `waiting_for_client` and
  `waiting_for_client_seconds`: a worker blocked on result slots identifies a
  suspended portal/result stream that the client is not consuming. Added
  `waiting_for_client` diagnostics to `mdp.sessions` as well.
- Permanent `INSERT` now writes parquet directly with DuckDB `COPY` instead
  of materializing a DuckDB temporary table to Arrow and writing through
  PyArrow. Single-job `INSERT` uses a lazy target-typed view; coalesced multi-job
  batches still share a temporary table. Partitioned `INSERT` uses
  `COPY ... PARTITION_BY` into staging and the existing partitioned catalog
  commit; RANGE auto-creation and LIST routing retain the catalog semantics.
- Raised the default DML worker DuckDB thread count from 1 to 4. Explicit
  `dml.worker_threads`/`MDTPDB_DML_WORKER_THREADS` values still override it.

## [0.8.0] — 2026-12-30

Minor release moving the query engine to **DuckDB 2.0.1**, completing the
PostgreSQL catalog surface for MDTPDB objects, and restoring lazy result
streaming. MDTPDB remains beta until 1.0. Server is 0.8.0; `mdtpdb-client`
remains 0.7.3 (no client changes).

- Upgraded the query engine from DuckDB 1.5.4 to **DuckDB 2.0.1**. The Python
  integration uses the 2.0 relation/Arrow APIs, and the MDTPDB DuckDB dialect
  parses `B'...'`/`X'...'` literals and `~`/`!~` with DuckDB 2.0 partial-match
  semantics.
- Preserved compatibility defaults for existing queries: untyped `NULL` keeps
  historical `INTEGER` inference and the old single-arrow lambda syntax remains
  accepted (the new `lambda x: ...` syntax is also supported).
- Added `TIMESTAMPTZ_NS` support as the extended text type
  `mdp.timestamptz_ns` (OID 1900000025) with Arrow `timestamp[ns, tz]`.
- Regenerated the DuckDB function coverage manifest for 2.0.1: 3,327 overloads,
  1,166 names and 1,364 smoke cases; added the new 2.0 file-reader, external
  resource and parser-extension functions to the blocked-function policy.
- Added `mdp_duckdb_version()` and exposed `duckdb_version` in
  `mdp.server_info` and typed `GetServerInfo`.
- Exposed the `mdp.*` system views in `pg_class`, `pg_views`,
  `information_schema.tables` and `information_schema.views` with column
  metadata, and the public `mdp_*` SQL functions in `pg_proc`, so DBeaver lists
  them in the `mdp` schema.
- Restored lazy SELECT streaming after the DuckDB 2.0 upgrade: session workers
  use `connection.sql(...).to_arrow_reader(...)` for SELECT/WITH/VALUES instead
  of the DB-API `execute(...).to_arrow_reader(...)` path, which materialized the
  complete result and broke DBeaver portal batching.
- Added targeted tests for untyped NULL, B/X literals, partial regex, parser and
  type behavior, surviving type/function/catalog matrices, and DBeaver metadata
  discovery.
- Note: new DuckDB 2.0 database files use storage version 69 and cannot be
  opened by DuckDB 1.5; existing catalog files remain readable by 1.5 unless
  converted. DuckDB 2.0 also changes integer division/modulo by zero to an
  error and aborts explicit transactions on errors.
- Backup scope: backups remain the documented metadata + managed file snapshot
  contract. Point-in-time recovery is not supported or planned; MDTPDB has no
  transaction log for table changes and uses PostgreSQL transaction commands
  only for client compatibility. See [backup.md](doc/backup.md).

## [0.7.7] — 2026-12-29

- Added `mdp_cancel_dml('<operation_id>')` to cancel queued or running permanent
  DML jobs. Queued jobs become `cancelled` immediately; running jobs are
  interrupted cooperatively in the DML worker and finish as `cancelled`
  (SQLSTATE `57014`). The DML WAL records the cancellation; staged rewrite
  files are discarded and the target table remains unchanged.
- Added cooperative DuckDB cancellation to the DML worker process, with
  operation-to-worker cancellation routing for INSERT, UPDATE, DELETE, reorder,
  partitioned and batched DML paths.
- Updated the architecture document (EN/RU) for asynchronous catalog replication, read-only replicas, manual failover, the MooseFS-backed data layer, and permanent DML cancellation.

## [0.7.6] — 2026-12-29

- Added a server-wide read-only mode and read-only catalog replicas. Persistent
  DDL/DML, ingestion, compaction, metadata/full backups and background
  mutations are rejected; SELECT and temporary tables remain available.
- Added asynchronous catalog change-log replication: the primary serves
  committed change sets over a token-authenticated Arrow Flight action on its
  normal Flight port, and a replica pulls and applies them in order.
- Added `mdp_replication_status()` and `mdp_promote_replica([force])`, persisted
  replica role/epoch state, and manual promotion with read-only policy release.
- Added `replication` configuration and a documented seed/promotion procedure.
  Data files are expected through a shared or replicated filesystem; metadata
  databases stay local to each node.
- Added administrator monitoring views: superuser-only
  `mdp.replication_status` (role, versions, lag, timestamps, error) and
  `mode`/`read_only` columns in `mdp.server_info`.
- Added a high-availability runbook covering MooseFS-backed data, read-only
  replica setup, seeding, manual promotion, verification, and failure limits.

## [0.7.5] — 2026-12-29

Patch release adding single-database full backup and cross-host offline restore.
MDTPDB remains beta until 1.0. Server is 0.7.5; `mdtpdb-client` remains 0.7.3
(no client changes).

- Added the superuser SQL command
  `mdp_full_backup('<metadata.duckdb>', '<database>'[, ttl_seconds])`. The
  metadata backup is filtered to the selected database subtree, and only that
  database's managed data roots are snapshotted; after restore the server
  contains only that database. Users and roles remain global.
- Restore manifests now record `source_aliases` for relative catalog paths;
  `tools/restore_backup.py` supports `--metadata-backup` and rewrites paths
  correctly when the source Linux paths and working directory are unavailable
  on the restore host.
- The default snapshot registry location is now `data/snapshot_registry`, so it
  is writable under the standard service working directory.
- Documented single-database backup, cross-host restore and the new restore
  options.
- No client API changes; `mdtpdb-client` remains 0.7.3.

## [0.7.4] — 2026-12-26

Patch release updating the product display name and adding benchmark
documentation and tooling. MDTPDB remains beta until 1.0. Server is 0.7.4;
`mdtpdb-client` remains 0.7.3 (no client changes).

- Renamed the product display name from ModeTopDB to ModiTopDB. The repository,
  Python packages, Docker image, `MDTPDB_*` environment variables and installer
  identifiers retain the `mdtpdb` name.
- Added the benchmark report (EN/RU) with matched-resource DuckDB and
  ClickHouse comparisons, plus the benchmark scripts, ClickHouse schema assets
  and selected raw results under `testing/benchmark/`.
- Documented the query-performance interpretation and reproduction details.
- Cleaned official documentation and examples: removed personal host/path
  examples, private test addresses and real test credentials.
- No client API changes; `mdtpdb-client` remains 0.7.3.

## [0.7.3] — 2026-12-25

Patch release closing client type-support gaps, adding extended-type array
support and documenting per-client type behavior. MDTPDB remains beta until
1.0. Server and `mdtpdb-client` are both 0.7.3.

- Python client `execute()` now handles `TIME_NS` (string) and `UNION`
  (tag-preserving JSON string) in pandas results; `query()` keeps native Arrow.
- SQLAlchemy and Superset reflection now exposes custom `mdp` scalar types as
  `MDTPDBUserDefinedType` instead of `NullType`; extended arrays reflect as
  `ARRAY(TEXT)`, while pguint/ENUM arrays keep custom element types.
- Extended-type arrays (`UHUGEINT[]`, `HUGEINT[]`, `TIME_NS[]`, `INTERVAL[]`,
  `UNION[]`, `VARIANT[]`, nested arrays and others) now work through SQL DDL,
  CTAS, Flight ingestion/reads and PostgreSQL reads as exact text arrays
  (`text[]`/`list<string>`); their native DuckDB type remains in SQL/catalog
  and `mdp_get_ddl`.
- Added per-client type behavior pages (EN/RU) for Python, SQLAlchemy, Superset,
  Airflow, Spark, Kafka Connect, psql/psycopg, pgJDBC/DBeaver, Flight SQL JDBC,
  dbt and Power BI.
- Extended tag CI self-started coverage with extended-type, pguint, ENUM and
  Flight SQL integration tests.

## [0.7.2] — 2026-12-25

Feature patch release completing the DuckDB 1.5.4 type contract and the
PostgreSQL type/DDL compatibility layer. MDTPDB remains beta until 1.0.

- Completed the DuckDB 1.5.4 type contract: `HUGEINT`, `UHUGEINT`,
  `BIGNUM`/`VARINT`, `TIME_NS`, `TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`/
  `TIMESTAMP_NS`, `INTERVAL`, `BIT`, `UNION`, `GEOMETRY` and `VARIANT` now
  work through SQL DDL, Arrow Flight ingestion/reads and PostgreSQL reads.
  Durable storage uses text/JSON for Parquet-lossy types and restores the
  logical type on read.
- Added fixed PostgreSQL system types in `mdp` (`uint16`, `time_ns`,
  `timestamp_ns`, `bignum`, `union`, `geometry`, `variant`) with `pg_type`
  metadata and text wire values; all named ENUM types moved to `mdp`.
- Added pguint-compatible `uint1`/`uint2`/`uint4`/`uint8` PostgreSQL types and
  DDL aliases for the unsigned DuckDB types.
- Completed PostgreSQL array support: native array OIDs and element types,
  nested arrays, `UUID[]`/`JSON[]`, DBeaver array type names and DDL aliases.
- Added server-side `mdp_get_ddl()` DDL scripting and the `USE` database command.
- Preserved managed JSON types across `CREATE TABLE`, CTAS, SQL DML and Flight;
  exposed `MAP`/`STRUCT` and their arrays as PostgreSQL JSON OIDs.
- Normalized pgJDBC 42.7.15 `OPERATOR(pg_catalog.=<op>)` catalog lookups.
- `mdtpdb-client` remains 0.7.0; there are no client API changes.

## [0.7.1] — 2026-12-24

Patch release for Arrow Flight SQL prepared-statement interoperability.

- `ActionCreatePreparedStatement` now returns an Arrow `parameter_schema`
  inferred from statement placeholders and catalog column types for
  INSERT/UPDATE (with CAST/VARCHAR fallback). Arrow Flight SQL JDBC/DBeaver
  clients now see the bind parameter list and can execute parameterized
  prepared INSERT/UPDATE instead of failing with `parameter ordinal 1 out of
  range`.
- Added unit and Flight SQL integration coverage for prepared parameter
  schemas and parameterized prepared inserts.
- `mdtpdb-client` remains 0.7.0; there are no client API changes.

## [0.7.0] — 2026-12-24

Minor release focused on query observability and table-layout maintenance.
MDTPDB remains beta until 1.0.

- Added the structured SQL query log with retention (`query_log`), written
  asynchronously as JSON Lines by the PostgreSQL gateway and the
  coordinator/Flight service. Files rotate by UTC day and size, are pruned by
  age (default 30 days), mask passwords, truncate long SQL and are exposed
  through the superuser-only `mdp.query_log` system view. PostgreSQL and Flight
  SQL statements are covered without duplicating internal PG→Flight entries.
- Added `host` and `client_ip` to `mdp.query_log` and `mdp.active_queries` for
  SQL sessions. PostgreSQL now receives the real client peer through `PgProxy`
  instead of loopback; Flight uses the gRPC peer for login, Basic-auth and SQL
  paths.
- Added `ALTER TABLE <name> REORDER BY (...)` as a durable DML operation that
  rewrites sorted data one active partition at a time, with optional `WAIT`
  through PostgreSQL and asynchronous Flight SQL updates.
- Aligned DML scheduler and Flight gateway control-plane RPC deadlines with
  `dml.worker_timeout_seconds`. Long-running DML jobs are no longer falsely
  reported as failed after 600 seconds while their workers keep running; added
  startup cleanup for stale `.reorder-staging` directories.
- Updated `mdtpdb-client` to 0.7.0 in step with the server version series. The
  release includes the typed Flight API helpers and Node table-file/statistics
  protobuf messages added since client 0.5.2; the Airflow provider minimum is
  now `mdtpdb-client>=0.7.0`.

## [0.6.4] — 2026-12-24

- Added administrator-controlled DuckDB extension loading through the
  `duckdb_extensions` configuration (`enabled`, `install`, `directory`).
  Configured extensions are validated at startup and loaded into every
  session; `install: false` supports air-gapped preinstalled binaries.
  SQL `INSTALL`/`LOAD` remain rejected for users, and `SET`/`PRAGMA` attempts
  to change extension-policy settings are blocked by the SQL rewrite.
- Added the official DuckDB session-settings API:
  `mdp_set_setting('<name>', '<value>')` and `mdp_get_setting('<name>')`.
  It works through PostgreSQL and Flight SQL, is session-local, is reapplied
  after a session DuckDB process restart, and supports an allowlist of
  query/session options (TimeZone, Calendar, collations, default ordering and
  related settings). Extension-policy settings and resource limits stay
  outside this API.
- Added administrator documentation for preparing and installing DuckDB
  extensions offline, including Linux/Windows binary layout, official
  download URLs, read-only Docker mounts and offline `httpfs`/S3 setup.

## [0.6.3] — 2026-12-24

- Fixed Flight SQL result isolation after an error or an abandoned result
  stream. A stale slot/reply from a partially read or failed query could make
  the next query in the same session return rows or an error from the previous
  query. A new query now closes the previous result state, resets the session
  worker channel (preserving the session/temporary DuckDB file), and drains
  stale replies. Added regression coverage for abandoned and failed queries.
- Added the internal node-level table-file API for ansodp (`Node*` messages in
  `mdtpdb.flight`): list table files with sizes, row counts and partition
  paths; sample per-column value distributions for a table or one file;
  export a file-part as Arrow rows; and import Arrow rows into a target table
  with append/overwrite. The API is documented separately and intentionally
  not linked from the public documentation index.
- Documented the Flight SQL `catalog` session option for JDBC/DBeaver so the
  initial database can be selected through the JDBC URL or driver property.

## [0.6.2] — 2026-12-23

- Added an Arrow Flight SQL compatibility layer on the existing Flight
  listener. Standard protobuf commands now work alongside the legacy raw-SQL
  and JSON API: catalog/schema/table metadata, SQL info, query execution,
  update/DDL/CTAS, prepared statements with parameter binding, bulk ingest,
  session options, HTTP Basic/Bearer session authentication, `CancelFlightInfo`
  and empty key/type metadata results. Transactions and Substrait remain
  unsupported; multiple parameter sets are accepted for updates, not for query
  execution.
- Added the typed `mdtpdb.flight` control API on the Flight listener:
  Arrow-returning discovery/system-view/session-resource reads and typed
  mutations for symmetric session resources, users, roles, settings,
  compatibility info, backup/import, DML WAL reset, cancel/kill and manual
  compaction. `mdp.*` system views are now queryable through standard Flight
  SQL and the legacy query path. Existing JSON actions remain available.
- Added typed `mdtpdb.flight` helpers to `mdtpdb-client`: generated protobuf
  messages are exported and `MdtpFlightClient.typed` offers read/get/set/admin
  methods plus raw typed `read()`/`command()` calls. The client now depends on
  the same `protobuf` runtime as the server.
- Flight SQL now evaluates simple MDTP SQL info functions such as
  `mdp_version()`, `mdp_current_user()`, `mdp_session_id()`,
  `mdp_catalog_version()`, `mdp_is_superuser()` and
  `mdp_uptime_seconds()` through the shared protocol-neutral evaluator; these
  calls no longer fall through to the DuckDB session worker.
- Documented the PostgreSQL/Flight SQL/typed Flight interface compatibility
  matrix, including available capabilities and current gaps.
- Extended Flight SQL administration: standard SQL user/role management and
  catalog functions `mdp_backup_metadata`, `mdp_import_duckdb`,
  `mdp_dml_wal_reset`, `mdp_cancel`, `mdp_kill` and `mdp_compact`; added
  `mdp.users`, `mdp.settings`, `mdp.compatibility`, `mdp.server_info` and
  `mdp.system_views` system views.
- Simple combinations of MDTP SQL info functions now work in one SELECT in both
  PostgreSQL and Flight SQL, e.g. `SELECT mdp_version(), mdp_current_user()`.
- Flight SQL `CommandStatementUpdate` supports session temporary tables:
  `CREATE TEMP TABLE`, `INSERT`/`UPDATE`/`DELETE` on temp tables and `DROP
  TABLE`; temporary tables remain queryable through the same session.
- `CommandGetDbSchemas` and `CommandGetTables` expose the `mdp` schema and all
  system views (also with `include_schema`), and catalog-qualified
  `catalog.mdp.view` queries are accepted for DBeaver metadata browsing.
- Added the `protobuf` runtime dependency for the Flight SQL protocol
  messages, with the corresponding third-party license and build wheelhouse
  entry.
- Extracted a protocol-neutral `SqlCommandDispatcher` for catalog DDL, CTAS
  and DML. PostgreSQL and Flight SQL adapters now share that execution layer;
  the PostgreSQL connection's query mixin is a thin facade over a dedicated
  PG compatibility frontend, not a second implementation of catalog/CTAS/DML
  semantics.
- Deduplicated PostgreSQL administration: user/role/admin call parsing and
  execution now delegate to the shared `mdtpdb.sql.admin` service, including
  backup/import, DML WAL reset, cancel/kill, temp DDL and info functions. The
  PostgreSQL gateway keeps only protocol-specific result tables, SQLSTATE
  mapping and GUC compatibility.

## [0.6.1] — 2026-12-23

- Fixed a session-worker lifecycle deadlock after the OS or cgroup OOM killer
  terminates a worker. The reused `multiprocessing.Event` cancellation flag
  could leave the parent blocked in `set()`/`notify_all()` after a killed child
  was waiting on the event; the same risk existed for locked shared counters.
  Session cancellation and scalar shared state are now lock-free, so a killed
  worker can be restarted and closed without wedging the PostgreSQL gateway or
  blocking new connections.
- Replaced the share-based session resource model with automatic sizing from
  usable physical cores and a worker-memory budget:
  `threads_per_session` uses the physical-core table and memory is
  `worker_memory * threads / physical_cores`. The worker memory is
  `workers.process_memory_mb`, otherwise `workers.cgroup_memory_mb`, otherwise
  80% of physical RAM. Removed `sessions.resource_shares` and
  `sessions.memory_fraction`. Added `temp_root` (default `data/tmp`) for
  session DuckDB/spill files and background DML/compaction spill; removed
  `sessions.storage_dir`. Limits remain first-come-first-served (no memory
  reservation), DuckDB OOM keeps the worker/session alive, and deployments
  without cgroup/Job Object memory limits operate in a documented unsafe mode.
- Documented the product-level MDTPDB type system contract: the supported
  scalar, temporal and structured types, lifecycle guarantees across DDL/CTAS,
  Flight and DML, typing gates for casts/functions/CTAS/Flight, and candidates
  outside the initial contract. PostgreSQL/Arrow wire mappings remain
  implementation compatibility details.
- Added the initial type-system conformance gap list: enforcement, DDL type
  preservation, PostgreSQL metadata round-trips, structured types, Flight/DML
  schema checks, DuckDB-import auto-cast policy, external parquet-folder schema
  validation, legacy data and test coverage.

## [0.6.0] — 2026-12-21

- Added the optional `mdtpdb-superset` SQLAlchemy 1.4 compatibility package
  for Apache Superset 6.1. It registers the `mdtpdb` SQLAlchemy dialect and
  Superset engine spec, reflects MDTPDB schemas, tables, views and columns,
  and supports Superset connection tests, SQL Lab, table datasets and chart
  data queries. Superset identifies the database as MDTPDB, not PostgreSQL.
  The stock PostgreSQL dialect cannot create datasets because its
  identity/constraint reflection uses functions and types that MDTPDB does
  not implement.
- Added `pg_backend_pid()` to the PostgreSQL wire compatibility surface for
  Superset query cancellation metadata.
- Added the optional `mdtpdb-kafka-connect` Kafka Connect sink. It converts
  schemaful Kafka Connect values to Arrow and loads batches through MDTPDB
  Arrow Flight `do_put`; offset commit waits for Flight acknowledgement.
  Topic-to-table mapping, stable request ids, TLS settings and an example are
  included. The package includes a 10-million-record performance report and
  reproduction scripts under `examples/kafka/perf`.
- Added the optional `mdtpdb-spark` Spark 3.5 DataFrameWriter sink. It writes
  Spark batches through MDTPDB Arrow Flight `do_put`, supports append,
  overwrite, ErrorIfExists and Ignore modes, and includes a PySpark example.
  A 1-million-row read/transform/write ETL benchmark and reproduction script
  are included under `examples/spark/perf`.

## [0.5.3] — 2026-12-21

- Added the initial `mdtpdb-sqlalchemy` package: a SQLAlchemy Core dialect
  built on the PostgreSQL `psycopg` dialect, with MDTPDB reflection for
  schemas, tables, views and columns, parameterized SELECT, synchronous
  permanent DML through `WAIT`, and documented transaction/ORM boundaries.
  Server-side prerequisites: SELECT parameter binding in the Describe path,
  savepoint and `DEALLOCATE` command tags, and table aliases for
  schema-qualified columns.
- Added dbt Core support through the standard `dbt-postgres` adapter: checked
  view/table models, seeds, timestamp snapshots and generic tests, incremental
  models with compatibility macros (including a `merge`-strategy alias to
  delete+insert and microbatch batches), dbt-style comments and parenthesized
  CTAS/INSERT queries, and `ALTER TABLE|VIEW ... RENAME TO` with managed-folder
  moves. Added an example project and an integration test.
- Added the optional `mdtpdb-airflow` package: an Airflow 3 provider with a
  `mdtpdb` Flight connection type, `MdtpdbFlightLoadOperator` for Parquet/CSV/
  JSONL loading through Arrow Flight `do_put`, idempotent request ids and an
  example DAG. Airflow loading does not use PostgreSQL DML.
- Reserved catalog OIDs below PostgreSQL's `FirstNormalObjectId` (16384) for
  system objects. Fresh catalogs could otherwise collide with `pg_catalog` /
  `information_schema` OIDs and produce duplicate metadata rows.
- Published `mdtpdb-client` 0.5.2 separately: complete license and notice
  metadata plus Apache copyright/SPDX headers; no client API changes.
- Added SQLAlchemy extended type coverage for JSON, UUID, arrays,
  numeric/decimal, temporal, interval, bit and binary values, plus a dedicated
  support-scope document linked from tool compatibility.

## [0.5.2] — 2026-12-20

- Renamed the online-store demo to RoastDuckStore: directory, module, database
  defaults, scripts, documentation and sample queries now use
  `examples/roastduckstore` and `roastduckstore`.

- Power BI DirectQuery compatibility is now covered by documentation and a
  regression test: basic connection setup, type discovery, table loads,
  aggregations/filters and date extraction (`YEAR` → `extract`) have been
  smoke-tested with Power BI Desktop's built-in PostgreSQL connector.
- Power BI / Npgsql connection setup: accept `DISCARD ALL`, `DISCARD PLANS`,
  `DISCARD SEQUENCES`, `DISCARD TEMP` and `DISCARD TEMPORARY` as no-op session
  resets with the PostgreSQL command tag instead of failing the sqlglot rewrite.
- Power BI / Npgsql type discovery: unqualified `pg_*` catalog relations
  (`pg_type`, `pg_namespace`, `pg_proc`, `pg_class`, `pg_range`, ...) are now
  routed to DataFusion's `pg_catalog` context instead of being resolved against
  `public`. This fixes connection failures such as
  `relation "public.pg_type" does not exist`.

- Power BI queries using a quoted `"$Table"` alias are no longer mistaken for
  parameterized statements; only real `$n` placeholders outside quoted strings
  and identifiers stay on the DataFusion path. This fixes server-side planning
  failures for functions such as `ABS` and `ROUNDUP` in nested Power BI SQL.
- Added a central [Tool compatibility](doc/tool-compatibility.md) documentation
  page (and Russian version) with the tested client/BI matrix and the checked
  Power BI DAX function list.
- Added a manual Power BI DAX coverage harness in `testing/powerbi/`: it connects
  to the local Analysis Services instance started by Power BI Desktop, runs a
  JSON manifest of DAX queries and reports coverage and folding failures.
- Expanded the Power BI DAX manual manifest to 69 cases and added a checked
  function report in `doc/powerbi-dax-coverage.md` (with a Russian version).
  Client-side Power BI folding errors are separated from MDTPDB-side failures.
- `mdtpdb-client` remains at 0.5.0; this patch has no client API changes.

## [0.5.1] — 2026-12-20

- Added buffer-backed partition operations: `ALTER TABLE ... ATTACH PARTITION
  ... FROM TABLE <source>` creates a new partition from an unpartitioned
  managed staging table, and `REPLACE PARTITION ... FROM TABLE <source>`
  atomically swaps an existing partition manifest after validating source
  schema and partition bounds. Source buffers remain available for
  inspection/retry and can be truncated or overwritten after the swap.
- Added `ALTER TABLE ... EXCHANGE PARTITION <p> WITH TABLE <source>`: swaps an
  existing partition with an unpartitioned managed staging table using hard
  links instead of copying parquet bytes. Source and target must share a
  filesystem; the source table receives the old partition data and can then be
  truncated or dropped.
- RoastDuckStore now uses a Kimball star schema (`dwh.dim_*`, monthly partitioned
  `dwh.fact_*`) over raw `staging` tables, with `analytics` views and an
  `etl.load_runs` ledger; `load_demo.py --reset` rebuilds the demo from
  scratch.
- Added the RoastDuckStore monthly ETL scenario: CSV → staging → server-side
  dedup/transform → clean buffers → validation → `EXCHANGE`/`ATTACH` partition
  swap, with merge/replace modes and `--reset-month`. The 2026-01 source fixture
  includes intentional duplicate order-item rows, and successful runs are
  recorded in `etl.load_runs`.
- Added complete third-party license texts under `licenses/`, including
  bundled Python, Rust and packaging-tool licenses.
- Added Apache-2.0 copyright/SPDX headers to first-party implementation source
  files and explicit modification notices for the patched `riffq` and `pgwire`
  sources.
- Packaging now ships `NOTICE`, `THIRD_PARTY_NOTICES.md` and `licenses/` in the
  Windows portable bundle/installers, Linux tarball and Docker image.
- `mdtpdb-client` remains at 0.5.0; this patch has no client API changes.

## [0.5.0] — 2026-12-20

**Headline:** process-isolated execution, crash-recovery hardening, compressed
and shared-memory ingestion, and complete catalog DROP coverage.

### Added

- Process-isolated runtime: PostgreSQL/Flight gateways, catalog and metadata
  services, session workers, DML write scheduler and workers, streaming
  ingestion workers and compaction maintenance, with supervision and restart.
- Worker containment via Windows Job Objects and optional Linux cgroup v2
  memory limits and process containment, plus a coordinator-wide admission
  queue for heavy work.
- Typed JSON process-boundary protocols; transactional catalog change log and
  published metadata read model.
- Reader leases and snapshot pinning: active result streams retain managed
  files, while destructive DDL is rejected while readers are active.
- Idempotent Flight ingestion and CTAS via `request_id` or
  `/* mdtpdb_request_id=... */`; `mdtpdb-client 0.5.0` exposes
  `put(..., request_id=...)`.
- Catalog schema 4, automatic 3 → 4 migration with a mandatory catalog-only
  pre-migration backup, a formal on-disk compatibility matrix and startup
  orphan/staging sweep.
- Backup manifest coverage for partitioned files and a restore drill;
  `mdp.dml_wal` completion/compaction observability; configured DML worker
  timeout (24 hours by default).
- Explicit managed parquet compression policy (`snappy` default, `zstd`, `none`)
  and client-side Flight stream compression (`lz4`, `zstd`); large ingestion
  batches use a reusable shared-memory transport.
- Complete DROP coverage: `DROP DATABASE`, `DROP SCHEMA ... [CASCADE|RESTRICT]`,
  `DROP USER`, `DROP EXTERNAL TABLE` and existing `DROP TABLE`/`VIEW`/`ROLE`,
  with grant/default-privilege cleanup and PostgreSQL SQLSTATE mapping.
- Parameterized permanent `INSERT`/`UPDATE`/`DELETE ... WAIT` routed through
  the host; file-level predicate prefilter for UPDATE/DELETE; partitioned DML
  and ingestion workers.
- Configurable per-user session limit (`sessions.max_sessions_per_user`, `0`
  disables it); the default total limit is raised from 8 to 50.
- Linux x86_64 installation tarball with an offline wheelhouse (including the
  patched `riffq`), `install.sh`, and a systemd unit with cgroup v2 delegation.

### Changed

- Catalog schema version 4. Version 0.4.1 cannot open it; upgrade requires a
  full backup and downgrade is restore-only.
- Managed parquet defaults to `snappy`, and all managed writers follow the
  compression policy. Flight uploads written by 0.5.0 are smaller than the
  uncompressed 0.4.1 files, with a documented CPU tradeoff.
- Full self-started integration and fault-injection coverage was expanded;
  the performance and compatibility findings are in the stabilization report.
- Server dependency on `mdtpdb-client 0.5.0`.

### Fixed

- Gateway child processes that ignore SIGTERM are now force-killed during
  shutdown instead of leaving the coordinator stop thread blocked.
- Linux systemd installations reusing Docker data can set
  `MDTPDB_WORKING_DIR=/app`; relative catalog paths (`data/...`) now resolve
  correctly instead of failing with `No files found`.
- A session worker killed by the OS/OOM killer no longer leaves PostgreSQL or
  Flight query executor threads blocked until service restart. Waiting queries
  fail promptly, the dead worker is reaped and stale cgroup leaves are cleaned.
- PostgreSQL `CancelRequest` now works in both plaintext and TLS listeners:
  DBeaver/JDBC Cancel stops the query instead of leaving it in
  `mdp.active_queries`.
- `mdp.active_queries` now includes running permanent DML jobs (with
  `operation_id`, `kind`, `table_name` and the DELETE/UPDATE/INSERT SQL), so a
  long DELETE no longer leaves only an unrelated session-side SELECT visible.
- New PostgreSQL/Flight connections no longer time out while a large
  multi-row INSERT stream is running: identity reads use the published
  metadata snapshot, and large DML SQL parsing no longer holds the catalog
  lock used by authentication.
- Parameterized permanent DML with `WAIT` no longer fails with a riffq
  DataFusion parse error.
- DML WAL duplicate delivery after a committed INSERT no longer fails the job
  or duplicates rows.
- DML `WAIT` polls the scheduler instead of holding a long-lived RPC open.
- Metadata read-model publication no longer creates duplicate column rows.
- Migration of an existing catalog creates and verifies its pre-migration
  backup before changing the schema.

### Notes

- Back up `data/system.db`, `dml.wal` and managed parquet before upgrading.
  0.4.1 cannot read catalog schema 4; there is no in-place downgrade.
- Compared with 0.4.1, reads were ~6–25% slower and local Flight ingestion was
  ~1.33× slower after shared-memory optimization; network upload with zstd was
  within ~9–10% of 0.4.1. See `doc/ru/stabilization-report.md`.
- Flight query-result compression is still not implemented; client-to-server
  `put` compression is supported.
- MDTPDB remains an OLAP derived store and is not recommended for production
  before 1.0.

## [0.4.1] — 2026-12-17

**Headline:** storage durability hardening, journaled catalog moves and the
package-level refactor.

### Added

- Durable catalog move journal (`catalog_move`) for `ALTER ... SET SCHEMA`,
  `DETACH TABLE` and `DETACH PARTITION`. A move intent is committed before the
  rename, the final metadata commit removes it in the same transaction, and
  startup recovery rolls back an unfinished move.
- Parquet files and their parent directories are fsynced before manifest
  commits; destructive operations commit catalog changes before deleting old
  files, so a failed commit leaves data in place.
- Catalog schema version 3 (in-place upgrade from older catalogs).
- Server dependency on `mdtpdb-client 0.4.1` (already released separately).
- Storage compatibility contract warning and vision drafts for reader pinning
  and in-memory metadata rollback.

### Changed

- Server startup, catalog services, PostgreSQL protocol handlers, DML executor,
  file writes and compaction helpers were reorganized into smaller packages and
  helpers. The external behavior is unchanged.
- `ALTER ... SET SCHEMA` and `DETACH` now use same-filesystem rename only;
  cross-filesystem moves fail with an explicit error.
- The catalog schema version is checked before migration, so a newer catalog is
  rejected safely instead of being overwritten.
- Partitioning is no longer labelled experimental in the documentation index.

### Fixed

- Destructive metadata operations no longer delete files before the catalog
  commit succeeds.
- Move operations have crash recovery and no longer leave a completed move
  without its metadata.
- Failed metadata commits no longer leave a pending move journal row that can
  be mistaken for a committed move.

### Notes

- Reader pinning/leases and rollback of the in-memory metadata graph after a
  failed persist remain open P1 work; see the vision drafts.
- Cross-filesystem moves need a future journaled copy path.
- DuckDB catalog checkpoint/backup durability remains a separate open item.
- MDTPDB is an OLAP derived store: keep source data or backups for recovery.
- Existing catalogs upgrade in place to schema version 3. A downgrade to 0.4.0
  is not guaranteed; keep a backup of `system.db` before upgrading.

## [0.4.0] — 2026-12-16

**Headline:** partition lifecycle, per-partition compaction and write safety.

### Added

- Declarative RANGE lifecycle: `ALTER TABLE ... SET PARTITION INTERVAL '1 month'`
  and `SET PARTITION RETENTION '12 months'`. Missing DATE/TIMESTAMP buckets are
  created automatically on INSERT/Flight ingest; expired active partitions are
  pruned after ingest and during compaction.
- Per-partition compaction and cleanup for background and manual compaction:
  manifest CAS, preservation of concurrent writer files, grace-period file GC
  and updated `rows`/`file_bytes`.
- Per-partition leases for DML and compaction; retention skips leased
  partitions, while DROP/DETACH/TRUNCATE PARTITION fails while a target is
  leased.
- `mdp.table_partitions` exposes `partition_interval` and `partition_retention`;
  `mdp.compaction_tables` and `mdp.compaction_files` include partition files.
- `EXPLAIN` appends a `partition_pruning` row with selected partition names and
  files (JSON) after static pruning, including an empty selection.
- DBeaver `Show all databases` works through live `pg_database` queries;
  unqualified and `pg_catalog`-qualified forms both reflect newly created
  databases.

### Fixed

- In-flight DML/compaction no longer race retention/drop/truncate of the same
  partition; partition files are protected by leases and manifest CAS.
- Database listing no longer depends on the stale cached catalog context in
  the PostgreSQL frontend.

### Notes

- Update of the partition key (row movement) remains rejected with `0A000`.
  HASH/composite partitions, external Hive, partition overwrite and dynamic join
  pruning remain ideas; the full write coordinator and backup/restore are in
  0.5.
- Development benchmark: 1,000,000,000 rows, 15 columns, 60 monthly partitions,
  36.3 GB; CTAS 794 s + repartition 311 s (~18.4 min). Details and warm query
  timings were kept in the separate benchmark workspace.
- Existing catalogs upgrade in place; partition policy columns are added.

## [0.3.4] — 2026-12-15

**Headline:** partitioned UPDATE/DELETE, consistent TEMP vs permanent table
resolution, and signed Windows installers.

### Added

- Permanent `UPDATE` and `DELETE` on RANGE/LIST partitioned tables: static
  partition pruning, per-partition file rewrite, atomic manifest swap across
  touched partitions, and updated `rows`/`file_bytes`.
- Permanent DML can reference catalog tables in `WHERE` subqueries and `USING`;
  qualified target columns such as `public.items.id` are preserved.
- Temporary tables now shadow unqualified catalog names consistently for
  `SELECT`, DML and `DROP`; schema-qualified names still address the permanent
  table.
- Windows installers are signed with a self-signed code-signing certificate;
  the public certificate (`MDTPDB-SelfSigned-CodeSigning.cer`) is published
  with the release.

### Fixed

- Permanent DML with a leading SQL comment and `WAIT` no longer falls through to
  DataFusion and fails with a parser error.
- `DROP TABLE <name>` now drops the session TEMP table rather than a
  same-named catalog table.
- Old partition files are cleaned best-effort after UPDATE/DELETE manifest
  swaps.

### Notes

- Updating the partition key of a partitioned row is still rejected with
  `0A000`; row movement is a separate operation. Per-partition compaction and
  the rest of Phase 0.4 remain future work.
- Windows installers are self-signed, not CA-signed: Windows shows an
  "Unknown publisher" warning until the certificate is trusted manually.

## [0.3.3] — 2026-12-15

**Headline:** experimental catalog-managed RANGE/LIST partitioning and
DBeaver multi-window stability.

### Added

- Catalog-managed RANGE/LIST partitions: `CREATE TABLE ... PARTITION BY`,
  explicit `ALTER TABLE ... ADD/DROP/DETACH/TRUNCATE PARTITION`,
  `TRUNCATE TABLE`, managed folder moves and `DROP TABLE` cleanup.
- In-place conversion of an existing unpartitioned managed table:
  `ALTER TABLE <name> PARTITION BY RANGE (<column>) INTERVAL '1 month'`
  (DATE/TIMESTAMP; day/month/year intervals).
- `INSERT` and Flight append split incoming Arrow rows by the partition key;
  static partition pruning in the SQL rewriter.
- `mdp.table_partitions` exposes partition bounds/values, file counts, rows
  and bytes.
- Partition metadata is stored in `catalog_partition`; existing tables remain
  unpartitioned.

### Fixed

- `pgwire` no longer buffers the entire result when `max_rows=0`; finite
  portal fetches are capped at 1,000,000 rows per call.
- Opening a second table in DBeaver no longer runs its `Describe` query in the
  Flight session that still holds the first table's suspended stream; this
  removes the 24GB server OOM seen with two table windows.

### Notes

- Partitioning in 0.3.3 is an experimental MVP. `UPDATE`/`DELETE` on
  partitioned tables, per-partition compaction, partition overwrite, external
  Hive partitioning and dynamic join pruning remain for 0.4.0.
- DML WAL remains binary v2; existing 0.3.2 catalogs upgrade in place.

## [0.3.2] — 2026-12-14

**Headline:** parallel DML, binary WAL, schema moves, query progress and
resource-safe DBeaver scrolling.

### Added

- `ALTER TABLE ... SET SCHEMA` and `ALTER VIEW ... SET SCHEMA` move objects
  between schemas in the same database. The caller must own the object (or be a
  superuser) and have `CREATE` on the target schema. Managed table folders move
  with the table; view references are rebased and dependent views are updated
  when a table moves.
- `mdp.active_queries.progress_percent` exposes DuckDB's query progress
  (0–100, `NULL` when unavailable).
- Permanent DML now runs one worker per table, so different tables are drained
  in parallel while each table remains ordered. `dml.max_parallel_workers` /
  `MDTPDB_DML_MAX_PARALLEL_WORKERS` caps the number of concurrent table workers
  (default 4).
- DML WAL switched to a binary v2 frame format with a compact payload and
  CRC32; the old JSONL format is not read. Group fsync is controlled by
  `dml.group_fsync` / `MDTPDB_DML_GROUP_FSYNC` (default false) and bounded by
  `group_fsync_window_ms` (5 ms), `group_fsync_max_records` (256) and
  `group_fsync_max_bytes` (8 MiB).

### Changed

- DML WAL is binary v2 with CRC32; the old JSONL WAL is not read.

### Fixed

- PG results are streamed end to end (Flight → PG frontend → riffq → pgwire)
  instead of being materialised before the first portal page; large table
  browses no longer exhaust server memory.
- DBeaver/JDBC portal continuation now keeps the unnamed portal alive inside an
  explicit transaction (`BEGIN`/`COMMIT` transaction status).
- DBeaver scroll re-queries use a cached Describe schema and an isolated Flight
  session for repeated same-SQL reads, avoiding stale cancellation errors and
  hangs at larger page sizes.
- User cancellation still returns `57014`; internal query replacement clears
  stale cancel state.

## [0.3.1] — 2026-12-13

**Headline:** production-oriented DML defaults, batched-loading guidance,
compaction deferral, fast TRUNCATE and metadata DETACH.

### Added

- `dml:` YAML block for `queue_size`, `insert_batch_jobs` and
  `insert_batch_wait_ms`; environment variables still override YAML.
- DML defaults are now `queue_size=10000`, `insert_batch_jobs=64` and
  `insert_batch_wait_ms=250`; the docs require batched INSERTs for DML loading
  and identify Arrow Flight as the normal bulk path.
- `compaction.defer_if_dml_pending` (default true): background compaction
  yields while permanent DML is queued/running; status `deferred`.
- `TRUNCATE TABLE` for managed tables: one empty parquet file and manifest swap,
  without scanning rows; old files remain for compaction.
- superuser-only `DETACH TABLE <name> TO '<path>'`: remove the catalog entry
  and move the whole table folder; target must be outside every database.
- `mdp.compaction_status` exposes `defer_if_dml_pending`, `deferred_runs` and
  `last_defer_reason`.

### Changed

- DML defaults: `queue_size=10000`, `insert_batch_jobs=64`,
  `insert_batch_wait_ms=250`.
- Documentation requires batched INSERTs for DML loading and names Arrow Flight
  as the normal bulk-loading path.
- Windows installers for 0.3.1 (unsigned).

## [0.3.0] — 2026-12-12

**Headline:** persistent asynchronous DML for managed tables, DBeaver workflow
fixes and the native-vs-permanent DML documentation.

### Added

- Asynchronous permanent-table `INSERT`/`UPDATE`/`DELETE`: statements are
  validated and queued, then executed by one parent-side writer in FIFO order.
- `WAIT [seconds]` for queued DML; it uses the same queue and returns the
  completed job, its `operation_id`, row count or error.
- Durable DML ingress WAL (`data/dml.wal`) with fsync before acknowledging a
  queued job; pending jobs are replayed at startup.
- Bounded queue (`MDTPDB_DML_QUEUE_SIZE`, default 100); full submissions block
  instead of dropping work.
- Consecutive permanent INSERT jobs for one table are coalesced into one parquet
  file (`MDTPDB_DML_INSERT_BATCH_JOBS`, default 32), with a short coalescing
  window (`MDTPDB_DML_INSERT_BATCH_WAIT_MS`, default 10 ms).
- Compaction time budgets: `max_run_seconds` stops a run between tables/batches;
  `max_batch_seconds` interrupts one merge with DuckDB's interrupt hook.
  Completed batches are committed and unfinished work is left for the next run.
- Basic `CREATE TABLE name (columns)` without `AS SELECT` creates an empty
  managed table and parquet file, enabling DBeaver-style create-then-write.
- Permanent DML binds `$n` parameters before enqueueing, fixing DBeaver/JDBC
  import batches such as `INSERT ... VALUES ($1, $2)`.
- Superuser-only `SELECT * FROM mdp_dml_wal_reset('RESET')` emergency reset:
  waits for the active job, cancels queued work, archives the old WAL and
  starts a fresh one.
- Documentation now clearly separates native DuckDB DML on TEMP tables from
  the queued permanent DML contract.
- DML on TEMP tables keeps DuckDB's `RETURNING` and `ON CONFLICT`; those
  restrictions apply only to permanent DML.
- Documentation states that DBeaver is the only tested GUI/SQL UI; psql and
  JDBC/pgJDBC are mandatory test clients.
- Windows portable bundle and per-user/all-users installers for 0.3.0 (unsigned).
- `mdp.dml_queue` system view for queued/running/completed jobs and errors.
- `UPDATE` privilege for permanent-table updates.

### Fixed

- `BEGIN`/`COMMIT`/`ROLLBACK` now return PostgreSQL command tags
  (`BEGIN`/`COMMIT`/`ROLLBACK`) instead of `SELECT 0`, while remaining no-ops.
  This fixes DBeaver/pgJDBC operations that require the transaction status.

### Notes

- Permanent DML is an ingestion-compatibility path; bulk loads should use
  Arrow Flight. `RETURNING` and `ON CONFLICT` return `0A000`.
- `UPDATE`/`DELETE` rewrite only affected parquet files through a staging
  directory and atomically swap the manifest; unaffected files are reused.

## [0.2.9] — 2026-12-12

### Added

- Object ownership: every database, schema, table and view records an owner;
  the owner has all privileges without a GRANT.
- `ALTER TABLE/VIEW/SCHEMA/DATABASE ... OWNER TO user_or_role`, permitted to
  the current owner or a superuser.
- `REASSIGN OWNED BY old_owner TO new_owner` (superuser only), moving database,
  schema, table and view ownership.
- Ownership is exposed through `pg_class.relowner`, `pg_namespace.nspowner` and
  `pg_database.datdba`.
- Bootstrap `main`/`public` are owned by the bootstrap administrator.
- A role that still owns objects cannot be dropped; reassign them first.

### Added (password recovery)

- `tools/reset_password.py` for offline recovery when the only superuser has
  forgotten the password; the server must be stopped. It prompts for the new
  password and updates only `catalog_user.password_hash`.
- Administrator-guide recovery instructions for both cases: another superuser
  exists, or the forgotten account is the only superuser.

### Tests

- Ownership regressions for owner grants, role ownership, ALTER OWNER,
  REASSIGN OWNED, bootstrap ownership, catalog owner fields and owner DROP.
- Offline password-reset tool tests.
- GitHub Actions SQL regression setup now installs `sqlglot`, and the
  self-started image test set covers ownership and bootstrap recovery.

## [0.2.8] — 2026-12-12

### Fixed

- Catalog views are now scoped to the connected user. `pg_catalog.pg_class`,
  `pg_attribute` and `information_schema.tables/columns` no longer expose tables
  or columns the user cannot access, matching the grants used by SELECT.
- riffq catalog contexts are cached per `(database, user)` and the lazy catalog
  source is user-scoped. Superusers still see all objects.

### Tests

- Limited-user catalog regressions cover hidden tables and columns, separate
  grants for two users, and admin visibility.

## [0.2.7] — 2026-12-12

### Fixed

- `CREATE USER` and `ALTER USER` no longer return a synthetic result set.
  `Describe` had no fields while Execute returned rows, which made pgJDBC
  raise `Received resultset tuples, but no field structure for them` and
  desynchronized the session. Both commands now return no result set, as in
  PostgreSQL.

### Documentation

- Added an end-to-end administrator walkthrough (tables, users, table grants,
  role membership and access checks) covered by an integration test.
- Corrected password examples to use at least 8 characters.
- Moved the TIMETZ offset and JSON OID performance material into type
  compatibility and removed the separate table-of-contents entries.

## [0.2.6] — 2026-12-11

### Changed

- The environment-provisioned bootstrap user (`MDTPDB_USER` /
  `MDTPDB_PASSWORD`) is always a superuser. Regular users created with
  `CREATE USER` remain unprivileged until granted explicitly.
- Removed the `MDTPDB_SUPERUSER` option and updated Docker/Compose quick starts
  and documentation. Existing bootstrap users are promoted on restart.

### Fixed

- Created databases, schemas and tables now record their owner, and
  `PermissionChecker` honors ownership. A user with `GRANT CREATE ON SCHEMA`
  can read the table they created without a separate `GRANT SELECT`.
- Quick-start commands now create an administrator that can run
  `CREATE TABLE ... AS SELECT` as documented.

### Tests

- Added CTAS/table grant regressions and ownership unit tests.

## [0.2.5] — 2026-12-11

### Fixed

- `Describe` now ignores leading SQL comments when classifying a statement.
  DBeaver keeps the `-- comment` prefix when it splits a `Ctrl+A` script, so
  a comment-prefixed `SELECT` was described with an empty schema and then
  returned tuples without field structure. The same desynchronized response
  also made later queries appear to return the previous result.

### Tests

- Added a regression for comment-prefixed statements executed through the
  extended protocol.

## [0.2.4] — 2026-12-11

### Fixed

- pgJDBC/DBeaver no longer receives DuckDB's synthetic `INSERT`/`UPDATE`/
  `DELETE` row-count as a result set. DML without `RETURNING` now executes
  without exposing tuples, eliminating `Received resultset tuples, but no
  field structure for them`. `RETURNING` still returns rows.

### Tests

- Added a JDBC DML regression and limited-user catalog coverage for
  `pg_catalog`, `information_schema`, `pg_settings` and unknown-relation
  fallback.

## [0.2.3] — 2026-12-11

### Fixed

- Catalog-only queries now fall back to a typed empty result when a relation
  is unknown or a catalog provider cannot answer, instead of surfacing an
  opaque JDBC error.
- `pg_settings` queries are executed against a real in-memory settings table,
  so filters, projections and aggregates work beyond the single
  `search_path` regex.

### Tests

- Added a contract test covering all 58 `pg_catalog` and 15
  `information_schema` relations used by DBeaver/psql/JDBC metadata code.

## [0.2.2] — 2026-12-11

### Fixed

- DBeaver's unqualified `SELECT reset_val FROM pg_settings WHERE name = 'search_path'`
  lookup is now answered by the PostgreSQL frontend instead of being forwarded
  as `public.pg_settings`. The previous path returned `42P01` and surfaced in
  DBeaver as `SQL Error: Internal jdbc driver error`.
- Added a regression test for the DBeaver `pg_settings` lookup.

### Compatibility

- No SQL or catalog compatibility changes.

## [0.2.1] — 2026-12-11

### Added

- PostgreSQL JSON type OID 114 for DuckDB `JSON` columns via the standard
  Arrow JSON extension marker, with `MDTPDB_JSON_OID=0` as a text fallback.
- Native UUID OID 2950, `TIMETZ` OID 1266, and `varbit` OID 1562 handling.
- NULL-preserving PostgreSQL arrays for DuckDB `LIST` results.
- `MDTPDB_TIMESTAMP_NS_AS_TEXT` (default `1`) returns full nanosecond text;
  set it to `0` for the lossy PostgreSQL `timestamp` representation.
- Managed CTAS roundtrip preservation for `TIMETZ`, `INTERVAL`, `BIT`, `UUID`
  and `TIMESTAMP_NS`.
- DBeaver type metadata for `INTERVAL`, `TIMETZ`, UUID and `varbit`.

### Changed

- `MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE` now defaults to `0` in 0.2.x.
  Forced first-login password change is opt-in with `1` and is planned to
  become the default closer to 1.0.
- Documentation now states that a fresh volume contains only `main`, while an
  existing volume preserves all previously created databases (including a
  possible `postgres`).
- Project development now requires Python 3.12.
- GitHub CI runs only for release tags/manual dispatch; branch and pull-request
  testing is local.

### Fixed

- Managed tables created with `CREATE TABLE ... AS SELECT` no longer lose
  `TIMETZ` offsets, interval microseconds, bit strings, UUID types or timestamp
  nanoseconds through the parquet roundtrip.
- DBeaver can open a SQL editor before the first password change and execute
  `ALTER USER current_user WITH PASSWORD ...` while user-table queries remain
  blocked until the change succeeds.
- `CREATE OR REPLACE TABLE` refreshes catalog column types.

## [0.2.0] — 2026-12-09

### Breaking changes

- The public SQL namespace was renamed from `mdtpdb_*` to `mdp_*`.
  SQL functions, session settings, the system schema and Prometheus metric
  names now use `mdp` (for example `mdp_query()`, `mdp.sessions`,
  `mdp_threads`, `mdp_queries_total`).
- The old `mdtpdb_*` SQL names and `mdtpdb.*` schema are removed. The Python
  package, `MDTPDB_*` environment variables and product name remain unchanged.

### Compatibility

- No deprecated aliases are provided in this release.
- Existing SQL scripts, views, backups containing old view SQL, Grafana
  dashboards and Prometheus alert rules must be updated.

## [0.1.12] — 2026-12-09

### Added

- Dedicated metadata service process over ZeroMQ REQ/REP. Sessions request only
  the tables/views and grants needed by the current SQL; the full catalog is no
  longer copied into every session process.
- ZeroMQ PUSH/PULL control channels for session workers; the shared-memory slot
  pool is kept for Arrow batches.
- Dirty catalog persistence: one transaction for changed/deleted objects,
  no `repository.load()` after normal DDL, and the explicit
  `SELECT mdtpdb_refresh_metadata()` superuser function for a manual reload.
- Catalog lock diagnostics in `mdtpdb.sessions` and `mdtpdb.active_queries`:
  `locked_by`, `blocked_by`, `lock_state`.
- `pg_get_viewdef()` support for DBeaver DDL generation and view columns in
  `information_schema.columns` / `pg_catalog.pg_attribute`.
- riffq type-compatibility patch: `TIME`/`TIMETZ` and `INTERVAL` are returned
  as PostgreSQL types instead of NULL, and `UBIGINT` is returned as NUMERIC
  without overflow.
- Regression coverage for the metadata service, worker transport, dirty
  persistence, restart, locks, DBeaver/JDBC, data loading, catalog commands,
  joins, backup, EXPLAIN and Linux/Windows runs.

### Fixed

- `EXPLAIN` over a catalog view no longer loses the database metadata subset
  and fails with `3D000`.
- Worker restart after a child crash now cleans the old shared-memory segment.

### Compatibility

- Patched riffq is built into the Docker image and must be used for the
  Windows/Linux type fixes. `TIMETZ` still loses its original offset,
  `TIMESTAMP_NS` is limited by PostgreSQL microseconds, and JSON/ENUM/LIST
  NULL-item limitations remain documented.

## [0.1.11] — 2026-12-08

### Added

- Online metadata-only backup over PostgreSQL:
  `SELECT * FROM mdtpdb_backup_metadata('<server-path>')` creates a
  standalone DuckDB catalog with users, roles, grants, default privileges,
  table metadata, views and the schema version. The catalog is copied with
  `COPY FROM DATABASE` under the catalog lock; parquet table data is not
  included. Superuser only.
- The same operation is available as the Flight action `backup_metadata` and
  the optional `tools/backup_metadata.py` client.
- Backup documentation now covers metadata-only backup and recovery after a
  full server loss from metadata + file backups.

### Documentation

- Deployment and source-build chapters are separated.
- External Hive partitioning and partition pruning are documented.
- SQL reference now lists the supported commands, privileges and system
  functions for the current version.

## [0.1.10] — 2026-12-07

### Added

- PostgreSQL-style non-login roles: `CREATE ROLE`, `DROP ROLE`,
  `GRANT <role> TO <user>`, `REVOKE <role> FROM <user>`. Users inherit grants
  assigned to their roles; `mdtpdb.roles` lists memberships.
- `SELECT mdtpdb_import_duckdb('<path>'[, '<database>'])` imports a DuckDB
  database file into a new parquet-backed catalog database. All base tables
  from all user schemas are copied; `main` maps to `public`; views are counted
  as skipped. Superuser only.
- SQL regression suite (`tests/integration_sql`) with a runner that builds a
  fresh image, starts a temporary server and executes end-to-end SQL scenarios.
- Catalog-driven DuckDB function/operator coverage: all 2,948 function
  overloads/945 names are classified; 1,190 simple signatures have generated
  `LIMIT 0` smoke checks and blocked functions are tested against `42501`.

## [0.1.9] — 2026-12-07

### Fixed

- Prepared-statement `Describe` no longer breaks queries with trailing line
  comments. The metadata wrapper now places the query on its own line before
  the closing parenthesis, so `--comment` cannot consume it. This affected
  DBeaver's `select ... --comment` path with `42601`.

## [0.1.8] — 2026-12-07

### Fixed

- Query passthrough is enabled by default for local and Windows starts, not
  only in Docker. This fixes SQL with trailing line comments (for example
  `...--comment`) being parsed by DataFusion. Set
  `MDTPDB_RIFFQ_PASSTHROUGH=0` to restore the old opt-out behavior.

## [0.1.7] — 2026-12-07

### Fixed

- Permission errors from `CREATE TABLE ... AS SELECT` now return SQLSTATE
  `42501` instead of a generic `XX000`.

## [0.1.6] — 2026-12-06

### Added

- `GRANT SELECT ON VIEW <name>` and `REVOKE SELECT ON VIEW <name>`;
  `GRANT ... ON TABLE <view>` also resolves views.
- View creation validates that the creator can read every referenced table.
- Before executing a view, every referenced table and nested view is checked
  against the caller's grants. A view grant alone does not bypass base-table
  permissions.

## [0.1.5] — 2026-12-06

### Security

- `CREATE USER` over PostgreSQL now requires a superuser. Previously any
  authenticated user could create a `SUPERUSER` account.
- `GRANT` and `REVOKE` now require a superuser; a regular user can no longer
  grant privileges to themselves or revoke other users' privileges.
- `CREATE DATABASE` requires a superuser.
- `CREATE SCHEMA` and `CREATE EXTERNAL TABLE` / `REGISTER TABLE` now require
  `CREATE` on the database/schema, preventing catalog creation without a grant.
- Catalog permission failures return SQLSTATE `42501`.

## [0.1.4] — 2026-12-06

### Fixed

- `REVOKE <privilege> ON [TABLE|SCHEMA|DATABASE] ... FROM <user>` now removes
  the matching catalog grant. Previously the statement was parsed as a grant
  and left access unchanged. `REVOKE ALL` removes all grants on the target
  object.

## [0.1.3] — 2026-12-06

### Added

- PostgreSQL-compatible `CREATE USER <name> WITH PASSWORD '...' [SUPERUSER]`
  and `ALTER USER [CURRENT_USER|<name>] WITH PASSWORD '...'`.
- First-login password change: new users and a freshly bootstrapped
  administrator must replace the initial password before other queries.
  `ALTER USER current_user WITH PASSWORD '...'` clears the requirement.
- Deny-by-default permissions for named users with no grants; `SHOW TABLES`
  now shows only objects the user may read.
- Runnable user-management scripts: `examples/create_user.py`,
  `create_user.ps1`, `create_user.sh`, `create_user.sql`,
  `change_password.sql`.

### Fixed

- PostgreSQL `CancelRequest` is handled by the TLS proxy and uses unique
  per-connection backend keys, so DBeaver/JDBC Cancel cannot target the wrong
  session.
- Authentication reads the published metadata snapshot, avoiding transient
  `Authentication failed` while `GRANT`/user creation refreshes the catalog.

## [0.1.2] — 2026-12-06

### Fixed

- The TLS proxy now replaces riffq's constant BackendKeyData `(0, 0)` with a
  unique per-connection key. With several PG connections open, a CancelRequest
  can no longer cancel the wrong session.

## [0.1.1] — 2026-12-06

### Fixed

- PostgreSQL `CancelRequest` (the Cancel button in DBeaver/JDBC) now cancels
  the active session query through the TLS proxy instead of being rejected.
  The client connection stays usable, the query returns `57014`, and a
  following query in the same session works normally.

## [0.1.0] — 2026-12-06

First stable release.

### Added

- Data-loading guide: Arrow Flight ingestion, batching, compaction and
  parquet-folder external tables.
- Administrator guide: deployment, privileges, limits, backup, TLS, upgrades
  and troubleshooting.
- Runnable examples for Flight loading, batch loading, parquet folders,
  queries, compaction and administrative checks.

### Included from 0.0.10

- `KILL '<session_id>'` and Flight action `kill`.
- Operational system views: `active_queries`, `database_sizes`,
  `table_sizes`, `system_metrics`, `privileges`, `default_privileges`.
- Compaction views: `compaction_status`, `compaction_tables`,
  `compaction_runs`, `compaction_errors`, `compaction_files`.

## [0.0.10] — 2026-12-06

### Added

- `KILL '<session_id>'` and `SELECT mdtpdb_kill('<session_id>')` terminate a
  session and its DuckDB child. A superuser may kill any session; other users
  may kill only their own. The current session is refused.
- Flight action `kill` with the same semantics.
- Operational system views: `active_queries`, `database_sizes`,
  `table_sizes`, `system_metrics`, `privileges` and `default_privileges`.
- Compaction system views: `compaction_status`, `compaction_tables`,
  `compaction_runs`, `compaction_errors` and `compaction_files`.

## [0.0.9] — 2026-12-06

### Fixed

- Cancelling a query now force-kills the session's DuckDB child if the
  interrupt does not unwind within two seconds. The session database is kept
  on disk and reopened by the next query, so the connection is usable again.

## [0.0.8] — 2026-12-06

### Fixed

- DBeaver extended-protocol queries without `$n` placeholders bypass
  DataFusion even when the client attaches an unused parameter list.
- A comment-only statement sent by DBeaver after `SELECT ...; -- note` is
  treated as an empty query instead of a syntax error.

## [0.0.7] — 2026-12-05

### Fixed

- DBeaver and other extended-protocol clients now bypass DataFusion for
  statements with an empty parameter list, so `SELECT ...; -- note` works.
- `EXPLAIN` and `EXPLAIN ANALYZE` rewrite catalog tables before execution.

## [0.0.6] — 2026-12-05

### Added

- Experimental riffq query passthrough: normal `SELECT`/`WITH`/DML without
  parameters bypass DataFusion, while `pg_catalog`, `information_schema`,
  `SHOW`, `SET`, transactions and PostgreSQL session functions stay on the
  catalog router. Built from a small patch on official riffq 0.4.1; see
  `packaging/riffq/`.
- The all-users Windows installer now configures the metrics port.

### Fixed

- A trailing `-- comment` after a semicolon is no longer counted as a second
  statement; diagnostic functions work with inline comments.
- `current_database()`, `current_user`, `current_setting()` and `version()`
  keep their PostgreSQL values under passthrough.

## [0.0.5] — 2026-12-05

### Added

- Prometheus-compatible `/metrics` endpoint and `/healthz` probe.
- Query, error, auth-failure, permission-denied and Flight-ingestion metrics.
- Dynamic session, catalog, disk and process gauges.
- TLS configuration for PostgreSQL, Arrow Flight and HTTPS metrics.
- TLS-only PostgreSQL listener; plaintext PG startup is rejected.
- Per-session Flight tokens; the session UUID alone is no longer enough.
- Optional bearer token for the metrics endpoint.
- Read-only S3/MinIO external tables via DuckDB `httpfs`.
- SQL-scope-aware CTE resolution: nested, recursive, shadowing and correlated
  CTEs no longer resolve to catalog tables by mistake.
- Superuser backup manifest (`mdtpdb.backup_manifest`) for file-level copies.
- Diagnostic SQL functions: `mdtpdb_version()`, `mdtpdb_session_id()`,
  `mdtpdb_current_user()`, database/schema, uptime, catalog version and
  superuser flag.
- Metrics, security and S3 documentation in English and Russian.

## [0.0.4] — 2026-12-05

### Added

- The project is now licensed under the **Apache License 2.0**.
- `LICENSE`, `NOTICE` and `THIRD_PARTY_NOTICES.md`.
- Windows installers show the license page and install the license/notice files
  with the application.
- Docker image includes the license and third-party notices.

### Changed

- Package metadata declares `license = "Apache-2.0"` and ships `LICENSE`.
- Documentation and README link to the license and third-party notices.

## [0.0.3] — 2026-12-05

### Added

- `SELECT mdtpdb_query('<sql>')` / `SELECT * FROM mdtpdb_query('<sql>')` — a
  raw-SQL escape hatch for queries that the PostgreSQL frontend cannot parse.
  The inner SQL is still checked by the normal rewrite, catalog and privilege
  layer. The first use case is DuckDB `ASOF JOIN` with `ON`.
- Documentation for unusual join forms and the ASOF limitation.
- README keywords, architecture diagram, a comparison with a plain DuckDB
  server / PostgreSQL proxy, and the project motivation.

### Published artifacts

- Docker image `cap83/mdtpdb:0.0.3` (`latest` points to the same digest).
- Windows installers `MDTPDB-Setup-0.0.3.exe` and
  `MDTPDB-AllUsers-Setup-0.0.3.exe`.

## [0.0.2] — 2026-12-05

### Added

- PostgreSQL-style **default privileges** for future tables/views and schemas,
  stored in the catalog and applied when objects are created:
  `SELECT mdtpdb_alter_default_privileges(...)`.
- Quick start in English and Russian with start/connect/INSERT/SELECT examples.
- Documentation split into an English root (`doc/`) and Russian translations
  (`doc/ru/`).
- Windows per-user and all-users installers for 0.0.2; Docker Hub image
  `cap83/mdtpdb:0.0.2`.

### Fixed

- `CREATE TEMP TABLE t (...)` with a column list was treated as a catalog table
  reference.
- `INSERT INTO temp_table (columns) VALUES ...` was rejected as a non-temporary
  table.

### Removed

- Legacy `sqlgate` implementation and its test.
- Old `src/client.py` example (replaced by `testing/flight_demo.py`).

## [0.0.1] — 2026-12-04

Initial public release.

### Added

- PostgreSQL-wire and Arrow Flight endpoints; DuckDB catalog and parquet
  storage.
- Catalog commands, SQL rewriting, grants and database/schema management.
- Per-session DuckDB processes, Flight `do_put` ingestion, compaction and
  monitoring views.
- Promotion of temporary tables to permanent parquet tables (session-side
  `COPY`), idle-session suspension with persistent temporary databases, and
  query cancellation.
- Nested types (`LIST`, `STRUCT`, `MAP`, `JSON`) over PostgreSQL and Flight.
- Prepared statements and pg_catalog compatibility for psql/DBeaver.
- Windows per-user and all-users installers.
