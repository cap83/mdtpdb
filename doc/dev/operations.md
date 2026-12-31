# For developers: operation execution path

> Internal developer note; not included in the public table of contents.

**Russian version:** [operations.md](../ru/dev/operations.md).

This document describes which classes participate in the main ModiTopDB
operations and which path a command takes from the protocol entry point to its
result or side effect. It is a map of the current code, not a separate behavior
specification; if the document and code disagree, the code and tests are the
source of truth.

## 1. Components and ownership

| Component | Where | Responsibility |
|---|---|---|
| Coordinator | `src/mdtpdb/server/server.py::MdtpServer`, mixins in `server/components/` | Builds the process, owns child services, sessions, metrics, metadata publication and DML/ingest/compaction adapters. |
| Catalog service | `catalog/rpc/service_process.py::CatalogServiceProcess`, `catalog/operations/service.py::CatalogService` | Single owner of the DuckDB catalog and its changes; commits metadata and publishes the change log. |
| Metadata service | `metadata_service/service.py::MetadataService`, `metadata_service/read_model.py::MetadataReadModel` | Keeps the session-facing snapshot and serves a narrow per-query metadata slice. |
| PostgreSQL gateway | `protocols/postgres/gateway.py::PgGatewayProcess`, `protocols/postgres/connection.py::MdtpPostgresConnection` | `riffq` + PostgreSQL protocol; parses SQL and calls the shared dispatcher. |
| Flight gateway | `protocols/flight/flight_gateway.py::FlightGatewayProcess`, `protocols/flight/flight_server.py::FlightServer` | Arrow Flight / Flight SQL / typed API transport. |
| Flight session service | `protocols/flight/flight_session_service.py::FlightSessionService` | Sessions, query tickets, reader leases, ingestion streams and admin actions. |
| Session worker | `session/sql_session_worker.py::SQLSessionWorker` | Long-lived worker with a DuckDB connection: SELECT, rewrite, temporary tables and results. |
| SQL dispatcher | `sql/dispatcher.py::SqlCommandDispatcher` | Shared catalog, CTAS and DML layer for PG/Flight SQL. |
| Catalog mirror/client | `catalog/metadata/mirror.py::CatalogMirror`, `catalog/api/client.py::CatalogClient` | Local snapshot copy and RPC facade over the catalog service. |
| DML scheduler | `dml/scheduler/write_service.py::DmlWriteScheduler`, `dml/scheduler/queue.py::DmlQueue`/`DmlWal` | Queue and WAL for permanent DML; runs inside the catalog service. |
| DML executor/workers | `dml/workers/executor.py::DmlExecutor`, `dml/workers/insert_worker_pool.py::DmlWorkerPool` | Executes DML files through worker processes and commits the manifest. |
| Ingestion workers | `storage/ingestion/ingest_worker_pool.py::IngestionWorkerPool` | Writes Arrow batches to Parquet for Flight ingest. |
| Compaction | `storage/compaction/service.py::CompactionServiceProcess`, `worker.py` | Background file merging, reader-lease checks and GC. |

The process diagram and invariants are described in more detail in
[`doc/arch.md`](../arch.md) and the ADRs in `doc/adr/`.

## 2. Entry points

### PostgreSQL

`MdtpPostgresConnection.handle_query`
(`protocols/postgres/handlers/connection_lifecycle.py`) passes SQL to
`sql_frontend.handle_pg_query` through `QueryCommandMixin`. `handle_pg_query`
classifies the command and selects one of these paths:

1. system/service calls (`mdp_*`, info, type/view introspection);
2. `parse_command` → catalog DDL → `_handle_catalog`;
3. `parse_create_table_as` → CTAS;
4. `submit_dml` → permanent DML;
5. everything else — `connection._reader(sql)`: the PostgreSQL session opens a
   Flight session (`MdtpFlightClient`), gets `query_reader`, and the
   rust/riffq-runtime streams rows to the client.

Thus **PostgreSQL does not execute SELECT through a separate implementation**:
it uses the same Flight session path as Arrow Flight, adding PG-specific
classification, types and transport.

### Arrow Flight SQL

`FlightServer.get_flight_info` / `do_get` / `do_put` parse Flight SQL `Any`
commands and call `FlightSqlService` or `FlightSessionService`. Queries go to the
same `SQLSessionWorker`; results return through result slots and Arrow batches.

### Typed Flight API

`FlightServer.do_action`/`get_flight_info` pass typed commands to
`MdtpFlightService` (`protocols/mdtp_flight/service.py`). Read commands return
Arrow tables; mutation commands return `CommandResult`. This is the main API for
administrative actions and `ansodp` integration, including the node API.

Public action types are listed in `FlightServer.list_actions`:
`login`, `logout`, `health`, `create_user`, `compact`, `backup_metadata`,
`cancel`, `kill`, plus standard Flight SQL actions
(`CreatePreparedStatement`, `ClosePreparedStatement`, `SetSessionOptions`,
`GetSessionOptions`, `CloseSession`, `CancelFlightInfo`) and
`mdtpdb.flight.Command` for typed commands. The typed API read/action commands
are listed in `protocols/mdtp_flight/protocol.py`
(`READ_COMMANDS`, `ACTION_COMMANDS`, `IMPORT_COMMANDS`).

## 3. Operation matrix

| Operation | Entry point | Main classes/methods | Result or action |
|---|---|---|---|
| Login/authentication, session creation | PG `handle_connect`/`handle_auth`; Flight action `login`/Basic auth | `MdtpPostgresConnection`, `ConnectionLifecycleMixin`, `FlightSessionService.login`, `CatalogIdentityService.authenticate` | `MdtpPostgresConnection` gets `user/password`; Flight returns `session_id`/`session_token` and creates a `SQLSessionWorker`. |
| SELECT/EXPLAIN/DESCRIBE/SHOW | PG query, Flight SQL query, Flight session | `handle_pg_query`, `FlightSessionService.query_start`, `SQLSessionWorker.exec_sql`, `MetadataServiceClient.resolve`, `build_query_metadata`, `rewrite_sql` | Result batches through PG/Flight; the reader lease is held until the ticket closes. |
| Catalog DDL | SQL `CREATE/ALTER/DROP/GRANT/...` (PG or Flight SQL update) | `parse_command`, `SqlCommandDispatcher.execute_catalog_command`, `CatalogService.execute`, `CatalogDDLService`/`CatalogLifecycleService`/`CatalogEnumTypeService`/`CatalogPermissionsService`/`CatalogPartitionService` | `_persist()`: DuckDB commit, change log and metadata publication; result is an empty/tabular response. |
| CTAS | SQL `CREATE TABLE ... AS SELECT` | `SqlCommandDispatcher.execute_create_table_as`, `CatalogWriteService.begin_promotion`/`finish_promotion`, `export_session_parquet` | Session worker writes Parquet; the catalog registers the file and commits the manifest. |
| Permanent DML | SQL `INSERT/UPDATE/DELETE/REORDER` | `SqlCommandDispatcher.submit_dml`, `ServerDmlMixin.submit_dml`, `DmlQueue.submit`, `DmlWriteScheduler`, `DmlExecutor`, `DmlWorkerPool`, `CatalogWriteService` | Job in `dml.wal`; the scheduler executes through a worker; the catalog commits the manifest; PG/Flight returns the job/row count (with `WAIT`, waits). |
| Temporary tables/DDL/DML | SQL with `TEMP`/a temp table | `_temp_table_ddl`, `SQLSessionWorker`, `SqlSessionRequired` | Changes stay in the session DuckDB; the catalog is not touched. |
| Flight ingest | Arrow `do_put` (JSON/typed/Flight SQL ingest) | `FlightServer.do_put`, `FlightSessionService.ingest_*`, `ServerDmlMixin.prepare_ingest_stream`/`finish_ingest_stream`, `IngestionWorkerPool`, `CatalogWriteService.prepare_ingest`/`commit_ingest` | Worker writes Parquet; the catalog atomically adds the file to the manifest; result is rows/bytes/schema. |
| Administrative SQL/actions | `mdp_backup_metadata`, `mdp_import_duckdb`, `mdp_dml_wal_reset`, `mdp_compact`, `mdp_cancel`, `mdp_kill`, `mdp_set_setting`/`mdp_get_setting`, typed actions | `AdminSqlExecutor`, `ServerObservabilityMixin`, `ServerDmlMixin`, `CatalogTransferService`, typed `MdtpFlightService._*` | Metadata/state/queue/subscriptions/new catalog; nothing beyond the named action. |
| Users, roles, permissions | `CREATE/ALTER/DROP USER`, `CREATE/DROP ROLE`, `GRANT/REVOKE`, `ALTER DEFAULT PRIVILEGES`, `GRANT ... ON ...` | `handle_pg_query` (user/role), `AdminSqlExecutor`, `CatalogService`/`CatalogIdentityService`/`CatalogPermissionsService`, typed `MdtpFlightService._create_user`/`_grant_role`/`_alter_default_privileges` | Commit metadata + publish snapshot; permissions become visible to new resolves. |
| Backup manifest / metadata | `mdp.backup_manifest`; `mdp_backup_metadata`; typed `BackupMetadataRequest` | `ServerObservabilityMixin.backup_manifest`, `storage/backup.py::build_backup_manifest`, `CatalogTransferService.backup_metadata` | Manifest is a read-only file list; metadata backup is a standalone DuckDB catalog file (without Parquet). |
| Node table-file API | `NodeListTableFilesRequest`, `NodeGetTableStatsRequest`, `NodeExportTableFileRequest`, `NodeImportTableFileRequest` | `MdtpFlightService._node_*`, `runtime/node_parts.py`, ingest path for import | List/statistics/export a file or create a new Parquet file in a table. |
| Background compaction | timer/`mdp_compact` | `CompactionServiceProcess`, `storage/compaction/worker.py`, `CatalogWriteService.apply_compaction` | New merged Parquet file and manifest replacement; old files are removed subject to reader leases/grace. |

## 4. Common SELECT path

1. PG: `handle_query` → `_run_query` → `handle_pg_query` → `_query_reader`.
   Flight: `FlightServer.get_flight_info`/`do_get` → `FlightSessionService.query_start`.
2. `FlightSessionService` validates `session_id`/`session_token` through
   `SessionManager.validate` and selects the `SQLSessionWorker`.
3. For a regular SELECT, `_ReaderLease` is created; it calls
   `CatalogService.acquire_reader_lease`, fixing the `catalog_snapshot`.
4. `SQLSessionWorker` calls `MetadataServiceClient.resolve`; the server builds
   `QueryMetadata` (`build_query_metadata`, `metadata_service/query_index.py`).
5. `rewrite_sql` checks permissions/tables, substitutes Parquet sources and
   returns the DuckDB SQL.
6. The worker executes SQL in DuckDB and places batches into result slots.
7. `query_next`/`query_release` (Flight) or the PG stream return batches; on
   completion `_QueryTicket`/`_ReaderLease` release admission and the lease.
8. Errors/pauses: `cancel`, `CancelFlightInfo` and closing the reader end the
   ticket and release resources.

Important: `metadata` and `SQLSessionWorker` live in different processes.
`MetadataService` does not own the DuckDB catalog; it receives snapshots from
the catalog service through `CatalogMirror`/`publish_metadata`.

## 5. DDL and the catalog

The common path for PG/Flight SQL:

```text
parse_command
  -> SqlCommandDispatcher.execute_catalog_command
  -> CatalogClient.execute (encode/decode command)
  -> CatalogService.execute
  -> operation service (DDL / lifecycle / enum / permissions / partitions)
  -> CatalogService._persist
  -> DuckDBMetadataRepository.save_changes
  -> CatalogService.publish
  -> MetadataService (incremental change set or full snapshot)
```

Operation classes:

| Commands | Service |
|---|---|
| `CreateDatabase`, `CreateSchema`, `CreateTable`, `RegisterTable`, `CreateView`, `AlterObjectSchema`, `AlterObjectRename` | `CatalogDDLService` (`catalog/operations/ddl.py`) |
| `Drop`, `TruncateTable`, `DetachTable`, drop database/schema | `CatalogLifecycleService` (`lifecycle.py`) |
| `CreateEnumType`, `DropEnumType`, `AlterEnumTypeAddValue` | `CatalogEnumTypeService` (`enums.py`) |
| `PartitionTable`, `AlterPartition`, `AlterPartitionPolicy` | `CatalogPartitionService` (`partitions.py`) |
| `Grant`, `AlterDefaultPrivileges`, `AlterOwner`, `ReassignOwned` | `CatalogPermissionsService` (`permissions.py`) + user/role helpers |
| `ShowDatabases`, `ShowSchemas`, `ShowTables` | `CatalogService._show_*` methods |
| `mdp_get_ddl`/`mdp_script_ddl` | `CatalogScriptingService` (`scripting.py`) |
| metadata backup / DuckDB import | `CatalogTransferService` (`transfer.py`) |
| CTAS/ingest/compaction commits | `CatalogWriteService` (`writes.py`) |

`CatalogService._persist()` always goes through `_commit_changes()` and
`publish()`. DML workers and ingestion workers do not change the catalog
directly: they pass prepared `state`/files to the catalog service, and the
catalog service performs the manifest commit.

## 6. DML

Permanent DML (not temporary tables) does not execute in the session worker:

1. `SqlCommandDispatcher.submit_dml` → `ServerDmlMixin.submit_dml` → `parse_dml`
   validates SQL, permissions and the table and returns a `DmlSpec`.
2. `DmlQueueClient` sends the job to `DmlWriteScheduler` (catalog service).
3. `DmlQueue.submit` first writes an enqueue record to `DmlWal`, then places the
   job into the in-memory queue.
4. The scheduler starts the table worker and calls `DmlExecutor` through the
   coordinator RPC.
5. `DmlExecutor` selects the path for INSERT/UPDATE/DELETE:
   - prefetch/prepare through `CatalogService.prepare_ingest`;
   - the file is written by `InsertWorkerProcess` (or partitioned staging);
   - `CatalogService.commit_ingest`/`apply_compaction` replaces the manifest.
6. `DmlQueue` records the result in WAL/state; PG/Flight receives the job
   (`status`, `operation_id`, `rows_affected`) or waits with `WAIT`.
7. On restart, `DmlWriteScheduler.start` calls `DmlQueue.recover` and parses
   queued jobs again.

Parallelism: different tables may run in parallel; for one table the scheduler
keeps ordering. `DmlWorkerPool` limits the number of worker processes;
memory/thread limits come from configuration.

## 7. Temporary objects and CTAS

- `CREATE TEMP TABLE`, temporary DML and changes in the session DuckDB are
  executed by `SQLSessionWorker`; `SqlCommandDispatcher` raises
  `SqlSessionRequired` when needed, and PG/Flight sends SQL to the session path.
- CTAS is a separate two-phase path: the catalog creates the target/metadata
  (`begin_promotion`), the session worker writes Parquet, then the catalog
  registers the file (`finish_promotion`). Idempotency is provided by
  `request_id`/`claim_request`.

## 8. Ingestion and Flight SQL

- `FlightServer.do_put` parses JSON/typed/Flight SQL ingest. For each stream,
  `FlightSessionService` prepares `state` (target, schema, mode, operation id),
  the worker writes batches, then `finish_ingest` passes the result to
  `ServerDmlMixin`/`CatalogWriteService` for the manifest commit.
- Flight SQL `CommandStatementUpdate` goes to
  `FlightSqlService.statement_update` → `SqlCommandDispatcher.execute_update` →
  catalog/CTAS/DML. Prepared statements keep SQL and bind parameters in
  `FlightSqlService`; `do_put` with `CommandPreparedStatementQuery` binds a table
  and executes update/query.
- Arrow Flight typed mutations (`MdtpFlightService.action`) are a separate
  control API; they do not go through the SQL dispatcher. Read commands return
  Arrow tables; mutation commands return `CommandResult`.

## 9. Backup and administrative actions

- `mdp.backup_manifest` calls
  `ServerObservabilityMixin.backup_manifest` → `build_backup_manifest`. It is
  read-only; nothing is copied to files.
- `mdp_backup_metadata` (PG/SQL) and `BackupMetadataRequest` (typed Flight) call
  `ServerObservabilityMixin.backup_metadata` → `CatalogClient.backup_metadata` →
  `CatalogTransferService.backup_metadata`. The latter runs DuckDB
  `COPY FROM DATABASE` into a separate file while holding `catalog._lock` and
  fsyncs it; Parquet data is not copied.
- `mdp_import_duckdb` goes through `AdminSqlExecutor` →
  `CatalogTransferService.import_duckdb`: reads the source DuckDB file, exports
  tables to Parquet and registers them in the catalog.
- `mdp_dml_wal_reset` → `ServerDmlMixin.reset_dml_wal` → `DmlQueue.reset_wal`
  (superuser; the queue/WAL is archived and queued jobs are canceled).
- `mdp_compact` → `ServerDmlMixin.compact` → compaction service.
- `mdp_cancel`/`mdp_kill` → `ServerSessionMixin`/session manager; the active
  worker receives cancel and the ticket/reader is released.
- `mdp_set_setting`/`mdp_get_setting` → `AdminSqlExecutor` →
  session/resource state; `SetSessionResourcesRequest` is the typed Flight
  equivalent for changing resources.

## 10. Where to look when debugging

- PG frontend and SQL classification: `protocols/postgres/sql_frontend.py`.
- Session and result: `protocols/flight/flight_session_service.py`,
  `session/sql_session_worker.py`.
- Metadata slice: `metadata_service/subset.py`,
  `metadata_service/query_index.py`.
- Catalog commit/publish: `catalog/operations/service.py`,
  `server/components/metadata.py`.
- DML: `dml/scheduler/queue.py`, `dml/workers/executor.py`,
  `dml/workers/insert_worker.py`, `catalog/operations/writes.py`.
- Files and manifest: `storage/files/store.py`, `storage/backup.py`,
  `storage/compaction/worker.py`.
- Public protocol: `protocols/mdtp_flight/protocol.py`,
  `protocols/flight_sql/protocol.py`, `protocols/flight/flight_server.py`.
