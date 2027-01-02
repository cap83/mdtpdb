# Versioning

MDTPDB uses `X.Y.Z` versions:

- **X — major**: large, breaking changes to the product or its contracts.
- **Y — minor**: new functionality.
- **Z — patch**: partially implemented new functionality or bug fixes.

The project is beta until 1.0. Breaking changes to SQL, the catalog schema, the
on-disk layout, packaging and configuration are possible between releases; no
migration guide is guaranteed before the stable 1.0 contract.

## Server and client versions

Since `0.9.3`, the standalone `mdtpdb-client` package is versioned in lockstep
with the server:

- `mdtpdb-client X.Y.Z` is built and published for every server version
  `X.Y.Z`, even when the client code did not change.
- The server package pins the matching client: `mdtpdb-client==X.Y.Z`.
- Pushing the server tag `vX.Y.Z` runs the client build and version check and
  publishes the `mdtpdb-client` release to PyPI. A separate `client-v*` tag is
  not required.
- Optional integration packages (`mdtpdb-sqlalchemy`, `mdtpdb-superset`,
  `mdtpdb-airflow`, `mdtpdb-spark`, `mdtpdb-kafka-connect`) keep independent
  versions and are not covered by this lockstep rule.

The typed MDTP Flight API exposes an independent major version through
`GetServerInfo` / `mdp.server_info`: `api_version = "v1"`, `api_major = 1` and
`supported_api_versions = ["v1"]`. The current protobuf package
`mdtpdb.flight` is the v1 contract; it remains beta until 1.0 and may change
before that. After 1.0, incompatible API changes require a new major version,
with the support window decided per change and advertised in
`supported_api_versions`.

Examples:

- `0.3.2` — patch: parallel DML and client-streaming fixes.
- `0.3.3` — patch: experimental, partially implemented partitioning plus
  DBeaver fixes.
- `0.4.0` — minor: completed partitioning functionality and its new surface.
- `0.4.1` — patch: storage durability hardening, journaled catalog moves and
  package-level refactor.

- `0.5.0` — minor: process isolation, crash-recovery hardening, compression and shared-memory ingestion, complete DROP coverage.
- `0.5.1` — patch: buffer-backed partition attach/replace/exchange, staged Kimball demo ETL and license-complete release artifacts.
- `0.5.2` — patch: RoastDuckStore rename, Power BI DirectQuery/Npgsql compatibility, tool compatibility documentation and DAX coverage harness.
- `0.5.3` — patch: SQLAlchemy Core dialect, dbt compatibility (seed/snapshot/merge/microbatch), Airflow Flight loading integration and refreshed documentation navigation.
- `0.6.0` — minor: Kafka Connect and Spark Flight sinks, Superset SQLAlchemy 1.4 compatibility package and `pg_backend_pid()` support.
- `0.6.1` — patch: automatic session resource sizing by physical cores and worker memory, `temp_root` for session/worker temporary files, type-system contract/gap documentation and a session-worker OOM-kill deadlock fix.
- `0.6.2` — patch: Arrow Flight SQL and typed Flight APIs, Flight SQL administration and temporary tables, DBeaver system-view metadata discovery, shared SQL execution/admin layers and interface compatibility documentation.
- `0.6.3` — patch: Flight SQL result isolation after abandoned or failed queries and the internal node table-file/statistics API.
- `0.6.4` — patch: administrator-controlled DuckDB extension loading (including offline installation) and official per-session DuckDB settings (`mdp_set_setting`/`mdp_get_setting`).
- `0.7.0` — minor: SQL query log with retention and host/client IP fields, `ALTER TABLE ... REORDER BY`, DML control-plane timeout hardening and aligned `mdtpdb-client` 0.7.0.
- `0.7.1` — patch: return Arrow Flight SQL prepared-statement `parameter_schema` so JDBC/DBeaver can bind and execute parameterized INSERT/UPDATE.
- `0.7.2` — feature patch: complete DuckDB 1.5.4 type contract, named ENUM/pguint types in `mdp`, PostgreSQL arrays/JSON/DDL scripting/USE and related PostgreSQL type compatibility.
- `0.7.3` — patch: Python client pandas `TIME_NS`/`UNION`, SQLAlchemy/Superset custom-type reflection, extended-type arrays and per-client type documentation; aligned `mdtpdb-client` 0.7.3.
- `0.7.4` — patch: benchmark documentation and tooling with matched-resource ClickHouse comparisons, product display name update and documentation cleanup; `mdtpdb-client` remains 0.7.3.
- `0.7.5` — patch: single-database full backup via `mdp_full_backup`, one-database metadata filtering, cross-host restore aliases and `--metadata-backup`; `mdtpdb-client` remains 0.7.3.
- `0.7.6` — feature patch: server-wide read-only mode, asynchronous catalog replication over a Flight action, read-only replicas, admin replication views, manual promotion and MooseFS-backed HA runbook; `mdtpdb-client` remains 0.7.3.
- `0.7.7` — feature patch: cancellation of queued/running permanent DML jobs via `mdp_cancel_dml` and refreshed HA/replication architecture documentation; `mdtpdb-client` remains 0.7.3.
- `0.8.0` — minor: DuckDB 2.0.1 upgrade with type/function/dialect compatibility, `TIMESTAMPTZ_NS`, DuckDB version discovery, PostgreSQL catalog exposure of mdp views/functions and lazy SELECT streaming; backups stay on the current file-level contract and PITR is not planned; `mdtpdb-client` remains 0.7.3.
- `0.8.1` — patch: typed Flight API v1 versioning, PostgreSQL-style EXPLAIN with `is_duckdb_explain` and persistent PRAGMA session settings, suspended-result diagnostics in `mdp.active_queries`/`mdp.sessions`, direct DuckDB COPY for partitioned and unpartitioned permanent INSERT, and DML worker threads default 4; `mdtpdb-client` remains 0.7.3.
- `0.9.0` — minor: query/stage profiling with DuckDB resources, operator plans, DML queue wait, local PG profiles, dedicated `profiling` config, Prometheus profile metrics, slow/error views and compaction phase timings; async permanent DML `EXPLAIN` error clarifies the queue boundary; `mdtpdb-client` remains 0.7.3.
- `0.9.1` — patch: `mdp_import_duckdb` registers database/schemas/tables in one catalog commit; refreshed storage durability contract and README final-review note; `mdtpdb-client` remains 0.7.3.
- `0.9.2` — patch: CI/test collection and scope fixes, Linux session-worker profile-queue shutdown fix, manual compaction available with background compaction disabled, and documentation/tooling cleanup; `mdtpdb-client` remains 0.7.3.
- `0.9.3` — patch: lockstep server/client versioning introduced; `mdtpdb-client` is now 0.9.3 and is published on server release tags; static project site published.
See [ROADMAP.md](../ROADMAP.md) for release themes.

## Catalog schema and migrations

The current `CATALOG_SCHEMA_VERSION` is `4`; the minimum supported incoming
schema is `3` (written by 0.4.1 and earlier). The format matrix is exposed through
`health()["formats"]`; for the catalog it reports `current=4`,
`min_supported=3`, `downgrade_supported=false`.

### Upgrade 3 -> 4

Schema 4 adds the transactional `catalog_change_log` and the idempotent
`catalog_request` registry. The first start of the new build on a schema 3
catalog migrates it in place:

1. a standalone catalog-only backup is created before any schema change
   (`<metadata_db>.schema3-backup-<UTC timestamp>.bak`);
2. missing tables and columns are added;
3. the schema marker is set to `4`.

If the mandatory pre-migration backup cannot be created, startup fails before
the migration starts. Catalogs newer than this build are rejected; catalogs
with schemas 1-2 need an intermediate release.

The pre-migration backup contains **catalog metadata only**, not parquet files
or `dml.wal`. It protects against a failed migration, not against loss of
production data written after the upgrade.

### Rollback policy

Stable 0.4.1 can open only schema 3 and rejects schema 4 before migration.
Therefore:

- **in-place downgrade is not supported**: do not manually lower the schema
  marker and expect a supported start of a schema 4 catalog;
- the supported rollback to 0.4.1 is restoring a **full pre-upgrade backup**
  taken with the server stopped (catalog, `dml.wal`, parquet files; see
  [backup.md](backup.md));
- the automatic catalog-only backup is suitable for aborting a failed migration
  before the first writes, but it does not contain data written after the
  upgrade;
- after restoring a catalog or backup, delete the derived
  `metadata_service.state.json` so the next upgrade cannot reuse a stale
  read-model snapshot;
- rolling back after new writes means accepting an RPO window: rows and files
  created after the backup are not present in the restored schema 3 catalog.

For rollback without data loss, take a full stopped backup and perform the
upgrade in an agreed maintenance window.
