# Storage Compatibility Contract and operation durability contract (draft)

> **About data storage.** MDTPDB is an analytical (OLAP) store, not a system of
> record. It is normal for an OLAP system to be a derived layer: data is loaded
> from source systems and can be restored from them or from a backup. MDTPDB is
> therefore not positioned as the only copy of important data — keep the source
> data or a backup, including for recovery from failures, file/catalog damage or
> an upgrade error. Below are the current guarantees and open limitations.

**Russian version:** [storage-compatibility-contract.md](ru/storage-compatibility-contract.md).

**Status:** audit + contract, 2026-12-16; updated for 0.9.1 on 2026-12-31. This
is not a legal contract and has not been approved as a public guarantee. Some
conclusions require experimental confirmation on the target hardware and
filesystems. Findings 5.1–5.8, P0-3 and P2 were closed on
2026-12-17/2026-12-19; the summary, limitations and checks are in sections 10–13.

**How to read this document.** Sections 2 and 5–9 are preserved as a historical
snapshot of the original audit (2026-12-16, before the P0 fixes), with closure
notes added to findings 5.3–5.8. Statements such as “now” and “not” in those
sections without notes refer to that audit state, not to the current code. The
current sections are 3–4 (objects and matrix) and 10–13 (status and current
state on 0.9.1). `metadata-rollback-vision.md` and `reader-pinning-vision.md`
remain design notes explaining the motivation; the implementation is described
in section 12.

## 1. Why a contract is needed

After 1.0, a user should understand:

- what a successful operation response means;
- what other sessions can see, and when;
- what happens on a process, OS, power or disk failure;
- which operations can be safely retried;
- which data is durable and which is temporary;
- which formats and versions are compatible across releases;
- how to perform backup/restore and what RPO/RTO is realistically achievable.

MDTPDB already has good local mechanisms (manifest, WAL, CAS, grace period),
but no single formal contract. Below is the operation map and the gaps found.

## 2. Failure model

> **Historical snapshot.** This section describes the audit assumptions as of
> 2026-12-16, before the P0 fixes. Current guarantees are in sections 4 and 10.

At least four scenarios must be distinguished:

1. **Process crash** — `kill -9`/abrupt process termination; the OS and disk
   caches remain alive.
2. **OS crash / power loss** — unsynchronized data in caches is lost.
3. **Disk loss / corruption** — loss or damage of individual files or volumes.
4. **Logical error** — wrong ordering, race condition, unhandled persistence
   error.

At the time of the audit, the code was mostly designed for process crashes.
Power-loss durability of parquet files was not separately guaranteed: there was
no explicit `fsync` before the manifest commit on the parquet write path. Since
2026-12-17, parquet files and parent directories are synchronized before the
manifest commit — see section 10.

## 3. Durable objects and formats

### Managed table

- Catalog: DuckDB file `metadata_db` (`data/system.db` by default) and its
  WAL/checkpoints.
- Data: parquet files in the table/partitions listed in the catalog manifest.
- Manifest: file names, rows, sizes, partitions, etc. inside the catalog.
- A parquet file is written through a temporary file + `os.replace`; the
  manifest changes after that.
- At the time of the audit there was no explicit `fsync` of the parquet file
  and parent directory before changing the manifest. Now the file and directory
  are synchronized before the manifest commit — see section 10.

### DML WAL

- Binary file `data/dml.wal`, magic `MDPDML2\0`, version 2.
- Before returning `queued`, the enqueue record is synchronized with `fsync`
  (or a group fsync when `dml.group_fsync` is enabled).
- After execution, a done record is written; background `compact()` shortens the
  WAL.
- The old JSONL format is not read; a magic/version mismatch is an error.

### Catalog schema

- `CATALOG_SCHEMA_VERSION = 4` (`catalog_meta.schema_version`);
  `MIN_SUPPORTED_CATALOG_SCHEMA = 3`. Automatic migration 3 → 4 is supported;
  versions newer than current are rejected, and versions 1–2 require an
  intermediate release.
- Before migration 3 → 4, a mandatory standalone copy of only the catalog is
  created (`<metadata_db>.schema3-backup-<timestamp>.bak`). If the copy cannot
  be created, the server does not start the migration. The copy contains
  catalog metadata, but not parquet files or `dml.wal`; a full rollback requires
  a full backup taken before the upgrade.
- `ensure_catalog_db()` adds missing columns and the service tables
  `catalog_move`, `catalog_change_log` and `catalog_request`.
- In-place downgrade is not supported (`downgrade_supported=false`). The normal
  rollback to an older version is restoring a full schema 3 backup; after
  restore, remove the derived `metadata_service.state.json`. The policy is
  described in [versioning.md](versioning.md).
- `catalog_change_log` stores the version and change set of each commit. The
  change-log entry and catalog changes are written in one DuckDB transaction;
  the snapshot version comes from this log.
- `catalog_move` stores durable intent for `ALTER ... SET SCHEMA`,
  `DETACH TABLE` and `DETACH PARTITION`: the intent is committed before the
  rename, and the final metadata commit removes it in the same transaction.
  Startup recovery rolls back an unfinished `target -> source` rename.
- Cross-filesystem moves are currently rejected with an explicit error.

### Parquet compression

- The policy is set by `parquet.compression` (`snappy`/`zstd`/`none`), default
  `snappy`; the environment override is `MDTPDB_PARQUET_COMPRESSION`.
- One policy applies to all managed writers: Flight ingestion, CTAS,
  DML INSERT/UPDATE/DELETE, partition rewrites, compaction and DuckDB import.
  `none` maps to DuckDB `UNCOMPRESSED` and PyArrow without compression.
- The setting does not change the catalog format or data readability; existing
  files are not rewritten until DML/compaction. Readers support mixed files.
- Changing the policy requires a restart. It is a write setting, not a format
  migration.

### Metadata service state

- Since 2026-12-19, the metadata service stores the last applied snapshot and
  version in `data/metadata_service.state.json` (next to `metadata_db`).
- This is derived read-model state, not authoritative storage: the catalog and
  parquet files are the source of truth. The file is not included in
  `mdp_backup_metadata()` or `mdp.backup_manifest`; backup procedures should
  treat it as a cache.
- On restart, the metadata service loads the file. If the file is missing, the
  catalog publisher publishes the baseline. If a stale file with a newer version
  remains after catalog restore, baseline publication may fail with a version
  mismatch; the restore procedure must remove or reconcile this file.

### Session storage

- Per-session DuckDB files and spill in `temp_root/sessions`.
- These are session temporary tables, **not** durable server data.
- At startup, `cleanup_session_storage()` removes old session directories.
- A session may survive idle suspend, but it is not guaranteed to survive a
  server restart.

### Query log and profiles

- `query-*.jsonl` and `profile-*.jsonl` are local best-effort observability
  files, not authoritative storage.
- Writes are asynchronous; sampling/queues may drop records, and on process
  crash the last buffered records may not be preserved.
- They are not included in `mdp.backup_manifest`, are not replicated and are not
  part of acknowledged-write RPO; retention is controlled by query_log and
  profiling.
- Use them as auxiliary data for auditing and incident analysis, not as proof
  that an operation completed.

### External/S3 tables

- The folder/URI belongs to the user or an external system.
- MDTPDB does not guarantee or copy the data; `DROP`/`TRUNCATE` do not remove it
  (external/S3 tables are read-only).

### Backup metadata

- `mdp_backup_metadata()` is a catalog-only copy, without parquet files.
- `mdp.backup_manifest` is a read-only file list; it copies nothing itself.
- Restore requires both the catalog and managed parquet files; external data is
  handled separately.
- Consistency is achieved by stopping/quiescing or checking `snapshot_version`
  during the copy; this is the operator’s responsibility.

## 4. Operation matrix (current as of 2026-12-31, 0.9.1)

The table describes the current guarantees after the P0 fixes, process-isolation
changes, closure of findings on 2026-12-19 and the 0.8.1/0.9.1 changes (see
sections 10–13). Parquet files are fsynced before the manifest commit; the DuckDB
catalog runs `CHECKPOINT` before publication, and on POSIX the catalog file and
parent directory are fsynced as well. A commit error reloads in-memory metadata
from the repository (fail-closed if reload fails). Reader leases, idempotency
`request_id`, common orphan sweep, DML WAL observability and the restore drill
are implemented; details and remaining limitations are in sections 12–13.

Legend:

- **ACK** — the moment the client receives a successful response;
- **Process crash** — what happens if the process dies before/after ACK;
- **Power loss** — loss of unsynchronized data; parquet, manifest and the DuckDB
  catalog are synchronized before/after commit, with the Windows directory
  fsync caveat;
- **Retry** — whether the operation can be safely repeated.

| Operation | ACK / commit point | Process crash / window | Power loss | Retry |
|---|---|---|---|---|
| Catalog DDL (`CREATE/ALTER DATABASE/SCHEMA/TYPE/VIEW`, user/role/grant) | after catalog commit | before commit the operation is not visible; empty folder/file may remain; commit error reloads in-memory metadata, failed reload → degraded mode | commit + CHECKPOINT; POSIX file/directory fsync, on Windows without directory fsync | retry DDL after checking state; use `IF NOT EXISTS`/`IF EXISTS` explicitly |
| `REGISTER TABLE` (external) | after catalog commit | before commit no record exists; after commit metadata is durable; files are not owned by MDTPDB | external data is outside the contract | retry is safe if the object does not exist yet |
| `CREATE TABLE ... AS SELECT` / promotion | parquet fsync (file + parent directory), then manifest commit | before commit — orphan parquet; after commit — table is visible | parquet fsynced; catalog durability: commit + CHECKPOINT, POSIX fsync | `/* mdtpdb_request_id=... */`: retry returns the recorded result; without request_id — new file names and an existing-file check |
| `CREATE TABLE (<columns>)` (empty managed table) | empty parquet fsynced, then manifest commit | before commit — empty parquet/folder may remain orphaned; after commit — table is visible | parquet fsynced; catalog commit + CHECKPOINT, POSIX fsync | no request_id idempotency; retry after checking whether the table exists |
| Flight `do_put` append/overwrite | parquet fsync, manifest commit, then response | before commit — orphan; after commit but before ACK — retry with the same `request_id` returns the result without adding data | parquet fsynced; catalog durability: commit + CHECKPOINT, POSIX fsync | `request_id` in command JSON: durable registry, in-progress claim and startup cleanup; without `request_id` append remains at-least-once |
| Permanent `INSERT` | `queued` after WAL fsync; result via `WAIT` | WAL replay; files with `operation_id`; narrow at-least-once window | WAL fsync; parquet fsynced; catalog durability: commit + CHECKPOINT, POSIX fsync | operation has `operation_id`; replay checks the manifest |
| Permanent `UPDATE`/`DELETE` | `queued`; `WAIT` after manifest swap | staged files; manifest CAS; old files are deleted after commit; orphans are possible | parquet fsynced; catalog durability: commit + CHECKPOINT, POSIX fsync | replay by `operation_id`; CAS protects against concurrent changes |
| `ALTER TABLE ... REORDER BY` (permanent DML) | `queued` after WAL fsync; `WAIT` after manifest swap | WAL replay; old files are retained while readers are active; orphans are possible | WAL fsync; parquet fsynced; catalog commit + CHECKPOINT, POSIX fsync | operation has `operation_id`; replay checks manifest/state |
| `TRUNCATE` non-partitioned | manifest is replaced by an empty file; old files are deleted after commit | before commit the old manifest is valid; after commit old files may remain orphaned until GC | parquet fsynced; catalog durability: commit + CHECKPOINT, POSIX fsync | retry after checking state; GC removes old files later |
| `TRUNCATE` partitioned | catalog commit before old files are deleted; partition leases | before commit the old manifest is valid; after commit old files remain until GC | parquet fsynced; catalog durability: commit + CHECKPOINT, POSIX fsync | check state; GC later |
| `DROP TABLE` managed | catalog commit before old files are deleted | with an active reader lease `DROP TABLE` is rejected before commit; after commit (no readers) files are deleted | catalog durability: commit + CHECKPOINT, POSIX fsync | check state; GC later |
| `DROP TABLE` external | catalog commit | external files are not deleted | external data is outside the contract | retry is safe after checking state |
| `DROP DATABASE/SCHEMA ... CASCADE` | catalog commit before files are deleted; reader lease check | with an active reader lease the operation is rejected; before commit old files are valid; after commit deletion is best-effort | catalog commit + CHECKPOINT, POSIX fsync | check state; retry after readers release leases |
| `DROP/TRUNCATE PARTITION` | catalog commit before files are deleted; lease check | `DROP PARTITION` is rejected before commit with an active reader lease; `TRUNCATE` publishes the manifest and does not delete old files while a reader is active | parquet fsynced; catalog durability: commit + CHECKPOINT, POSIX fsync | check state; GC later |
| retention (`prune_expired_partitions`) | catalog commit before files are deleted; lease check | with an active reader lease retention is deferred to the next run; no data is lost | catalog durability: commit + CHECKPOINT, POSIX fsync | check state; GC later |
| `ALTER TABLE ... PARTITION BY` (in-place repartition) | staged partition files fsynced; manifest commit switches the table to partitions; old flat files are deleted after commit | with an active reader lease the operation is rejected; before commit the old flat manifest is valid; after commit new partitions are active; `.repartition-*` may remain orphaned until startup sweep | parquet fsynced; catalog commit + CHECKPOINT, POSIX fsync | check state; retry after checking; staging cleanup |
| `ATTACH/REPLACE/EXCHANGE PARTITION` | files are copied/hard-linked and fsynced; one manifest commit; the source staging table is not consumed | before commit the old manifest is valid; after commit new files are active; old files are retained while readers are active; orphan staging is possible | parquet fsynced; catalog commit + CHECKPOINT, POSIX fsync | check state; `EXCHANGE` requires the same filesystem; the source retains the target’s old data |
| `ALTER TABLE ... RENAME` / `ALTER ... SET SCHEMA` | journal intent before rename; metadata commit removes the intent; startup recovery | with an active reader lease the operation is rejected before commit; with a remaining intent startup rolls back `target -> source`; before commit target may exist | file/directory fsync; catalog durability: commit + CHECKPOINT, POSIX fsync | check state; startup recovery |
| `DETACH TABLE/PARTITION` | journal intent before rename; metadata commit removes the intent; startup recovery | with an active reader lease the operation is rejected; an unfinished move is rolled back at startup | file/directory fsync; catalog durability: commit + CHECKPOINT, POSIX fsync | check state; startup recovery |
| `mdp_dml_wal_reset('RESET')` | superuser; waits for running jobs, cancels queued jobs, archives the WAL and creates a new one | running job completes; queued jobs are canceled with 55000; interruption of the reset operation itself requires WAL/catalog inspection | WAL archive + fsync of the new WAL; not a substitute for recovery | not idempotent; inspect `mdp.dml_queue`/WAL before retrying |
| `mdp_import_duckdb()` | exported files are fsynced; database, schemas and tables are registered in one catalog commit | before commit — orphan folder/files; after commit — import is fully visible; commit error rolls back metadata and removes the export; checkpoint/publication error after commit keeps the files | exported files fsynced; catalog commit + CHECKPOINT, POSIX fsync | no request_id idempotency; use a unique name; after a crash before commit inspect/remove the orphan folder |
| Compaction | merged files fsynced; manifest CAS; old files are deleted after grace | before CAS — old manifest; after — new manifest; old files may remain orphaned | merged files fsynced; catalog durability: commit + CHECKPOINT, POSIX fsync | CAS preserves concurrent changes; GC later |
| Query / read | not a durable operation | each query ticket holds a version-pinned reader lease for the result stream; managed files are not deleted or moved while the lease is active | — | DML/compaction retain old files; destructive DDL (`DROP TABLE`/`DATABASE`/`SCHEMA`/`PARTITION`, `DETACH`, `ALTER ... RENAME`/`SET SCHEMA`, `PARTITION TABLE`) is rejected until leases are released; `ATTACH/REPLACE/EXCHANGE` and `TRUNCATE` retain old files; external data is outside the contract |
| Query log / profiles | asynchronous local write; SQL ACK does not depend on it | the buffer may not survive a crash; sampling/queues may drop records; this is not authoritative storage | outside the durable contract; not included in backup/replication | do not use as proof that an operation completed |
| Backup metadata | `COPY FROM DATABASE`, fsync, `os.replace` | before `os.replace` the target file is absent; after it the target is complete; a temporary `.tmp` may remain; `mdp.backup_manifest` lists catalog, `catalog_wal`, `dml_wal`, managed files and partition files | file fsynced; RPO/RTO and the restore drill are described in `backup.md` and sections 12–13 | retry to a new path; restore needs catalog + parquet |

## 5. Critical findings of the original audit

> **Finding status.** 5.1 and 5.2 were fixed on 2026-12-17; 5.3–5.8 were closed
> on 2026-12-19 (summary in sections 10–12). This section is retained as a
> historical audit; current guarantees are in section 4 and remaining boundaries
> are in section 13.

### 5.1. Destructive operations delete/move files before the catalog is committed

> **Closed 2026-12-17.** `DROP`, `TRUNCATE`, `DROP/TRUNCATE PARTITION` and
> retention now commit the catalog change before deleting old files. Move
> operations use `catalog_move` and startup recovery; cross-filesystem moves are
> rejected.

In the code at the time of the audit:

- `_drop()` removed the table from the in-memory catalog, called
  `_remove_data()`, and only then `_persist()`;
- `_truncate_table()` for a partitioned table deleted parquet before `_persist()`;
- `_alter_partition()` on `drop`/`truncate` deleted the folder/files before
  `_persist()`;
- `prune_expired_partitions()` deleted folders before `_persist()`;
- `_alter_object_schema()` and `_detach_table()` moved the folder before
  `_persist()`.

If the process crashed (or `_persist()` failed) in this window, the files were
already gone while the catalog still had an old entry pointing at them. This is
**potential data loss**, not just orphan files.

For `DROP TABLE`, the dangerous case is: files were deleted, the catalog
deletion was not committed, and after restart the table exists but its data does
not. For `ALTER`/`DETACH`, data is not deleted but may be at another path; this
is an availability incident requiring recovery.

### 5.2. No fsync of parquet files and directories before manifest commit

> **Closed 2026-12-17.** Parquet files and parent directories are synchronized
> through `fsync` before the manifest commit (where the platform supports it).

`pq.write_table(table, temp_path)` + `os.replace()` do not guarantee that data
and the catalog record survive power loss:

- the parquet file itself is not `fsync`ed;
- the parent directory is not `fsync`ed after rename;
- catalog commit depends on DuckDB, but there was no single documented
  durability rule for the parquet + manifest pair.

A process crash usually survives the OS page cache, so this risk does not appear
on `kill -9` without a reboot. Power loss is a separate scenario that must
either be covered by fsync or explicitly excluded from the contract.

### 5.3. In-memory catalog is changed before `_persist()` and not rolled back on error

> **Closed 2026-12-19.** On a repository error, `_commit_changes()` reloads
> metadata from the repository and clears dirty state. If reload also fails, the
> catalog service enters degraded mode and rejects subsequent synchronized
> operations until restart. A `publish()` failure after a successful commit does
> not roll back committed metadata (this is a separate boundary). Tests:
> `tests/unit/catalog/test_catalog_durability.py`.

`_persist()` calls `repository.save_changes()` and then `publish()`. If the
DuckDB save fails after the in-memory graph is mutated, the caller receives an
error, but the in-memory state is already changed. The risk is higher for
file-bearing operations: a commit error can leave files and metadata
inconsistent, although the destructive order was already fixed (see 5.1). The
open questions were:

- whether in-memory state is rolled back;
- what the server sees after an error;
- whether work can continue without a restart.

### 5.4. No idempotency token for Flight ingest/CTAS

> **Closed 2026-12-19.** `do_put` has an optional `request_id` in command JSON;
> CTAS accepts a leading hint `/* mdtpdb_request_id=... */`. Results and
> in-progress claims are stored in `catalog_request`; a retry returns the
> recorded result, and unfinished claims are cleared at startup. The file token
> is deterministically derived from `request_id`, and manifest-file verification
> protects the commit-crash window from overwriting. Without `request_id`,
> append remains at-least-once.

Permanent DML has `operation_id` and WAL. `do_put`/`ingest`/`CTAS` had no shared
request-id. The scenario was:

1. the server wrote the file and committed the manifest;
2. the response was lost;
3. the client retried `append`.

The result was a duplicate. The choices were either to introduce a
request-id/idempotency key or explicitly document append as at-least-once and
require a unique key on the client side.

### 5.5. Readers did not have full snapshot pinning

> **Closed 2026-12-19 (reader leases).** Each query ticket in the coordinator
> acquires a version-pinned lease in the catalog service before the query starts
> and releases it after the result stream finishes, the session is removed or the
> ticket is closed. DML and compaction do not delete old managed files while a
> lease for an older version is active; destructive DDL (`DROP TABLE`,
> `DROP PARTITION`, `DETACH TABLE/PARTITION`, `ALTER TABLE ... SET SCHEMA`,
> `PARTITION TABLE`, `PRUNE` retention) is deferred or rejected until the lease
> is released. After a catalog service restart, the coordinator re-registers
> active leases. External/S3 files and deletion outside MDTPDB remain outside
> the guarantee.

- `DROP`/`TRUNCATE`/retention could delete files used by a running query.
- Partition DML deleted old files immediately after the manifest swap.
- Compaction deleted old files after `grace_seconds`, but that window was not a
  guarantee that the query had finished.
- Partition leases protected writers (DML/compaction/DDL), not readers; table
  DROP/ALTER did not check leases.

Conclusion: reads had no global snapshot isolation; a query could fail because
its file was deleted. This had to be either accepted and documented, or covered
by a query lease/snapshot pinning.

### 5.6. Incomplete orphan-file cleanup

After crashes, the following could remain:

- `*.tmp`;
- `.dml-staging/<operation_id>/`;
- parquet files not referenced by a manifest;
- folders left by failed promotion/import.

Some was cleaned by compaction/GC or the next run of an operation, but not all.
This was not data loss, but a risk of disk growth and ambiguous recovery.

> **Closed 2026-12-19.** The DML executor removes `.dml-staging/<operation_id>`
> on worker error/timeout, and partitioned DML no longer leaves staging after a
> failed job. At server startup a common sweep removes managed files outside a
> manifest, `*.tmp`, `.dml-staging`, `.ingest-staging` and `.repartition-*`;
> external/S3 tables are not touched. Tests: `tests/unit/catalog/test_orphans.py`.

### 5.7. DML WAL completion errors were suppressed

> **Closed 2026-12-19.** Errors from `append_done()`/`compact()` are logged with
> traceback, increment a counter and save the last phase/operation/error. Status
> is available through `mdp.dml_wal` (superuser) and the `wal_status` RPC. Tests:
> `tests/unit/core/test_dml_queue.py::test_wal_completion_errors_are_observable`.

After DML work, `append_done()` and `compact()` were called inside `try/except`,
but exceptions were ignored. If the WAL could not record `done` or compact, the
operation could look successful externally, but after restart the record would
remain pending and be replayed. File names carrying `operation_id` should avoid
duplicates, but this needed verification for all branches (INSERT batch, UPDATE,
DELETE, partitioned DML) and the error needed to be observable.

### 5.8. Backup/RPO/RTO were not formalized

> **Closed 2026-12-19.** `mdp.backup_manifest` now includes managed files of
> partitions and `dml.wal` (if present), and `backup_manifest_issues()` checks
> missing files and `snapshot_version` mismatch. A live restore drill was added
> (`tests/integration_sql/test_live_topics.py::test_backup_metadata_and_manifest_restore_drill`):
> metadata backup + manifest-driven parquet copying, deletion of live
> catalog/data, restoration and verification of a regular and a partitioned
> table. RPO/RTO and limitations are documented in `backup.md`: without
> replication/PITR, RPO equals the interval between successful backups; RTO
> depends on data volume and is measured by the drill. Metadata service state is
> derived and must be removed on restore. A full power-loss fuzz campaign
> remains a separate operations/CI extension, but crash/restore checks were
> added.

`mdp.backup_manifest` is only a list; `mdp_backup_metadata()` is only the
catalog. There was no documented RPO/RTO, no automatic verification of the
backup catalog against parquet files and no power-loss/restore test. For a
single node without replication, disk loss means loss of data beyond the last
backup.

## 6. Proposed contract rules

> Some rules in this section were already implemented on 2026-12-17: destructive
> commit order, fsync of parquet/directories, move journal and startup recovery.
> The remaining rules are requirements for a future contract; actual status is
> in section 10.

### 6.1. Commit order

For any operation that changes existing data:

1. **Do not delete or move files referenced by the old manifest until the new
   catalog state has been successfully committed.**
2. Additive operations: new file first (with fsync), then manifest commit.
3. Destructive operations (`DROP`, `TRUNCATE`, partition drop, retention):
   manifest commit first (or transition to a “deleted” state), then deletion of
   old files; deletion is best-effort/GC and retried later.
4. Moves (`ALTER ... SET SCHEMA`, `DETACH`): either copy + commit + delete
   source, or a journal/two-phase protocol; a crash must have an explicit
   recovery plan.

### 6.2. Durability ACK

Introduce explicit levels:

- **process-crash durable** — the operation survives kill -9;
- **power-loss durable** — data and manifest are synchronized (fsync);
- **disk-loss durable** — only with backup/replication.

For each public ACK, state the level. If power-loss durability is not guaranteed
for parquet, that must be stated explicitly rather than implied.

### 6.3. Format compatibility

- increase `catalog_schema_version` on incompatible changes; do not guarantee
  downgrade;
- `dml_wal_version` is 2; when the format changes, either convert old WAL or
  reject it explicitly;
- parquet is a standard file, but compatibility with external readers is not the
  same as compatibility with the MDTPDB catalog schema;
- session storage is ephemeral and not part of the durable contract;
- backup is catalog format + files, restored only by a compatible MDTPDB
  version (or after migration).

### 6.4. Retry behavior

- Permanent DML: operation_id + WAL replay; state exactly what is at-least-once
  and in which window.
- Flight `put`: add an idempotency key or explicitly document append as
  at-least-once.
- CTAS/DDL: explicitly describe retry behavior; do not promise exactly-once.

### 6.5. Reading and deleting files

- Either introduce a reader lease/pin for the result stream,
- or explicitly guarantee only absence of data loss, not successful completion
  of every query under concurrent DROP/COMPACTION/retention.

## 7. Test plan

Before declaring the contract, crash-injection tests are needed:

- kill -9 before/after parquet write, after `os.replace`;
- kill -9 before/after catalog commit, before/after the client response;
- kill -9 after catalog commit and before/after deletion of old files (expected
  result: no data loss; old files may remain orphaned until GC);
- kill -9 during a move after journal intent and after rename (startup recovery
  must restore the original path or leave an explicit error);
- power-loss simulation/fsync verification;
- repeating one `do_put` with the same/different request-id;
- DML WAL replay after a crash at different points;
- concurrent reader/DROP/compaction/retention;
- restore from metadata backup + parquet on a fresh host;
- upgrade/downgrade and rejection of a newer schema.

## 8. Fix priorities

**P0 — before any durability guarantees:**

1. **Closed 2026-12-17:** fixed delete/move order in destructive operations;
   move operations use a journal and startup recovery.
2. **Closed 2026-12-17:** parquet files and parent directories are synchronized
   through fsync before the manifest commit.
3. **Closed 2026-12-19:** the DuckDB catalog runs `CHECKPOINT` after commit
   (POSIX: fsync of the file/directory); a commit error reloads from the
   repository or enters degraded mode; checkpoint/reopen and backup/restore
   tests were added. RPO/RTO and the drill are described in `backup.md`.

**P1:**

4. **Closed 2026-12-19:** rollback of in-memory metadata via reload/degraded
   mode; see 5.3.
5. **Closed 2026-12-19:** version-pinned reader leases for query tickets; see
   5.5.
6. **Closed 2026-12-19:** `request_id` for Flight ingest/CTAS (5.4) and
   observability of WAL done/compact errors through `mdp.dml_wal` (5.7).
7. **Closed 2026-12-19:** startup orphan sweep (5.6) and recovery/restore tests.
8. **Closed 2026-12-19:** restore drill and RPO/RTO; see 5.8 and `backup.md`.

**P2:**

9. **Closed 2026-12-19:** formal version matrix in health and tests rejecting
   unsupported snapshot/change-set formats.
10. **Extended 2026-12-19:** fault-injection tests for commit/reload/publish/
    checkpoint, process restarts, reader leases, idempotency claims, backup
    manifest and WAL corruption. A permanent fuzz campaign in CI is not part of
    this branch.

## 9. Questions open at the time of the audit (2026-12-16)

> **Historical note.** Some questions were resolved by the 2026-12-17/19
> decisions: process-crash/power-loss levels are described in sections 10–12,
> reader leases protect readers, `request_id` was introduced for `do_put`/CTAS,
> `DROP TABLE` uses commit-then-GC, and external data is explicitly outside the
> contract. Remaining limitations and current status are in section 13.

- What maximum durability level do we promise after 1.0: process crash or power
  loss?
- Is replication/object storage needed, or only backup?
- Is it acceptable for a reader to fail under concurrent file deletion?
- Should `DROP TABLE` free space quickly or use safe two-phase deletion through
  trash/GC?
- Is an idempotency key needed for `do_put`, and how should it be passed (command
  JSON, header, request id)?
- Which parts of storage layout are a public contract and which are internal?

## 10. Fix status (2026-12-17 — 2026-12-19)

Closed in the current `main` branch:

- **P0-2, fsync:** new parquet files are synchronized before manifest commit,
  and the parent directory after rename. Covered for
  `FileStore.write_parquet_atomic`, session CTAS/export, partition COPY, staged
  table/partition DML swaps, compaction outputs, DuckDB import and metadata
  backup. Commit `eb05ac7`.
- **P0-1, deletion:** `DROP TABLE`, partitioned `TRUNCATE`, `DROP/TRUNCATE
  PARTITION` and retention now commit the catalog change before deleting old
  files. Deletion after commit is best-effort GC with a log warning; a failed
  `_persist()` leaves data on disk. Failure-injection unit tests were added.
  Commit `b1278cd`.
- **P0-1, moves:** `ALTER ... SET SCHEMA`, `DETACH TABLE` and `DETACH PARTITION`
  moved to journal + same-filesystem rename: intent in `catalog_move`, the final
  commit removes the intent atomically, startup recovery rolls back an unfinished
  rename, and cross-filesystem moves are rejected. Schema version was raised to
  3. Commit `3e7791b`.

Also **closed 2026-12-19**:

- **P0-3:** DuckDB catalog durability, checkpoint/restore drill.
- **P1, metadata rollback:** reload in-memory metadata on commit error and
  degraded mode on failed reload.
- **P1, other:** reader leases/snapshot pinning, Flight/CTAS idempotency,
  observability of WAL done/compact errors, common orphan cleanup, restore
  drill/RPO/RTO.
- **P2:** formal version matrix and extended fault-injection coverage.

Remaining limitations (not open findings, but contract boundaries):

- Cross-filesystem moves remain explicitly rejected until a separate journaled
  copy path exists.
- External/S3 data is not covered by reader leases or backup/restore; its
  preservation is the data owner's responsibility.
- Without replication/PITR, RPO equals the interval between successful backups.
- A permanent crash-window fuzz campaign has not been run in CI; the branch has
  deterministic fault-injection and restore tests.

Design notes:

- [reader-pinning-vision.md](ru/reader-pinning-vision.md) — motivation and
  limitations of reader leases (Russian);
- [metadata-rollback-vision.md](ru/metadata-rollback-vision.md) — motivation
  for reload/fail-stop (Russian).

## 11. Process-isolation changes (2026-12-19)

Process isolation did not change on-disk formats: parquet/manifest, DML WAL v2
and `CATALOG_SCHEMA_VERSION = 4` remain. Storage compatibility by format is
preserved. The owners of processes, recovery and transient-state maintenance
changed:

- Catalog service and metadata service are separate supervised processes with
  stable endpoints. If the catalog service fails, the coordinator restarts it,
  reconnects RPC clients, refreshes the mirror and reconnects the DML scheduler;
  the metadata service restores the read model from
  `metadata_service.state.json`.
- Metadata service state is a derived file not included in metadata backup; a
  stale file after catalog restore may cause a version mismatch (see section 3).
- Permanent DML runs only in DML worker processes; the coordinator has no
  DuckDB/parquet fallback. The worker RPC timeout defaults to 24 hours
  (`dml.worker_timeout_seconds` / `MDTPDB_DML_WORKER_TIMEOUT_SECONDS`, `0`
  disables it). On timeout/error, staging is removed and the manifest is not
  changed.
- Startup sweep removes common orphan files and staging directories; see 5.6.
- Interprocess control protocols use typed JSON/JSON-Arrow without `pickle`;
  bulk Arrow uses shared memory/direct worker IPC.
- Restart/recovery tests were added for catalog/metadata services, DML
  timeout/staging cleanup and duplicate delivery.

Storage findings from sections 5, 8 and 10 were closed in this branch; details,
tests and remaining limitations are in section 12.

## 12. Summary of finding closure (2026-12-19)

Closed findings and implementation:

- **5.3, P1 — metadata rollback.** On a `repository.save_changes()` error,
  `_commit_changes()` reloads metadata from the repository and clears dirty
  state. If reload fails, the catalog service enters degraded mode and rejects
  subsequent synchronized operations. A `publish()` error after a successful
  commit does not roll back committed metadata. Tests:
  `tests/unit/catalog/test_catalog_durability.py`.
- **P0-3, catalog durability.** After a successful commit, `CHECKPOINT` runs; on
  POSIX the catalog file and parent directory are also fsynced. Windows does not
  open the catalog file with a second handle (DuckDB holds an exclusive handle),
  so it remains `CHECKPOINT`. Tests: checkpoint/reopen and backup/restore drill.
- **5.4, idempotency.** `do_put` accepts optional `request_id` in command JSON
  (Python client: `MdtpFlightClient.put(..., request_id=...)`); CTAS accepts a
  leading hint `/* mdtpdb_request_id=... */`. `catalog_request` stores the
  in-progress claim and final JSON result; a retry returns the result, and
  unfinished claims are cleared at startup. The file token is deterministic, and
  manifest verification protects the commit-without-result-record window. Tests:
  `tests/unit/catalog/test_idempotency.py`,
  `tests/integration_sql/test_live_topics.py` (`request_id`).
- **5.5, reader leases.** Each query ticket acquires a version-pinned lease in
  the catalog service before `exec_sql` and releases it when the stream ends,
  the ticket closes or the session is removed. DML/compaction retain old managed
  files while a lease is active; destructive DDL is deferred or rejected;
  retention is deferred. After a catalog service restart, the coordinator
  re-registers active leases. Tests:
  `tests/unit/catalog/test_reader_leases.py`,
  `tests/unit/protocols/test_flight_session_admission.py`,
  `tests/unit/core/test_dml_executor.py`,
  `tests/unit/storage/test_compaction.py`.
- **5.6, orphan cleanup.** At server startup, unreferenced managed parquet/tmp
  files and `.dml-staging`/`.ingest-staging`/`.repartition-*` are removed;
  external/S3 tables are not touched. Tests:
  `tests/unit/catalog/test_orphans.py`.
- **5.7, WAL observability.** `append_done()`/`compact()` errors are logged and
  counted; `mdp.dml_wal` and the `wal_status` RPC show the counter and latest
  error/phase. Tests: `tests/unit/core/test_dml_queue.py`.
- **5.8, backup/RPO/RTO.** `mdp.backup_manifest` includes the catalog, catalog/DML
  WAL and managed partition files; `backup_manifest_issues()` checks missing
  files and version drift. `backup.md` describes RPO/RTO and the restore
  procedure; the live drill creates a metadata backup, copies manifest files,
  deletes live catalog/data, restores and verifies a regular and a partitioned
  table. Test: `test_backup_metadata_and_manifest_restore_drill`.
- **P2, versions/fault injection.** `GET health`/`health()` returns the `formats`
  matrix (`catalog_schema`, `metadata_snapshot`, `dml_wal`); unsupported formats
  are rejected. Unit/integration fault-injection tests were added for
  commit/reload/publish/checkpoint, process restarts, reader leases, idempotency
  claims, backup manifest and WAL corruption.

RPO/RTO (single-node, without replication/PITR):

- **Backup RPO** equals the interval between successful backups; a schedule of at
  least once per day is recommended to limit losses.
- **Acknowledged-write RPO under process crash** is 0 after a successful
  `commit + CHECKPOINT` (POSIX also fsyncs the file/directory) and parquet fsync.
  Power-loss durability additionally depends on the filesystem/disk and on
  Windows does not rely on an explicit catalog-file fsync.
- **RTO** is the time to copy parquet files + metadata backup and start/verify
  the server; there is no fixed SLA, and the value is measured by the restore
  drill for a specific data volume.
- Restore requires the same data-location paths, removal of the old
  `metadata_service.state.json` and, if DML WAL is not restored, of the old
  `dml.wal`; details are in `backup.md`.

Formats are unchanged relative to section 11: parquet/manifest, DML WAL v2,
`CATALOG_SCHEMA_VERSION = 4`, metadata snapshot format 1. The version matrix is
available in health, and incompatible versions are rejected at load.

## 13. Current state on 0.9.1 (2026-12-31)

0.9.1 does not change on-disk formats: catalog schema 4, metadata snapshot
format 1, DML WAL v2 and replication protocol 1 remain. The 0.8.1/0.9.0/0.9.1
changes do not alter the guarantees in the matrix:

- permanent `INSERT`/`UPDATE`/`DELETE` now write parquet through DuckDB `COPY`;
  WAL, operation_id, CAS and commit order remain unchanged;
- expanded profiling and the query log are local best-effort files, not included
  in backup/replication, and do not change acknowledged-write RPO;
- `ALTER TABLE ... REORDER BY` and partition operations were added to the matrix
  in section 4; their durability uses the same WAL/manifest/reader-lease
  mechanism;
- `mdp_import_duckdb()` registers the database, schemas and tables in one
  catalog commit, so a partially registered database is no longer created after
  a crash.

Remaining limitations at this date:

- `mdp_import_duckdb()` now registers the database, schemas and tables in one
  catalog commit: after `kill -9` there must be no partially registered database.
  An orphan folder/files remain if the process crashes before commit; request_id
  idempotency is still absent, so use a unique name and check/clean the orphan
  after a failure. Tests:
  `tests/unit/catalog/test_service.py::test_import_duckdb_file`,
  `test_import_duckdb_registration_failure_rolls_back_all_metadata`,
  `test_import_duckdb_keeps_files_when_publish_fails_after_commit`.
- `CREATE TABLE (<columns>)` has no request_id idempotency: after a failure,
  check whether the table exists; empty parquet/folder may remain orphaned.
- Cross-filesystem moves remain rejected; external/S3 data and its preservation
  remain outside the contract.
- Asynchronous catalog replication does not provide zero-RPO for acknowledged
  writes: the primary does not wait for the replica, and `dml.wal` and the DML
  queue are not replicated. For local process-crash RPO of acknowledged writes,
  the caveat in section 12 applies; disk-loss RPO is determined by the backup
  interval.
- A permanent crash-window fuzz campaign has not been run in CI; deterministic
  fault-injection and restore tests exist.
