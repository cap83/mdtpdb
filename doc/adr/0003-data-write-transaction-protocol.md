# ADR-0003: Data-write transaction protocol

- **Status:** Proposed
- **Date:** 2026-12-18
- **Branch:** `feature/process-isolation`
- **Depends on:** [ADR-0001](0001-target-process-architecture.md),
  [ADR-0002](0002-catalog-transaction-service.md)
- **Changes runtime behavior:** no. This ADR defines the contract for moving
  DML, ingestion and maintenance data work out of the coordinator.

## Context

The catalog/transaction service owns catalog commits and the change log. The
metadata service owns the session-facing read model. However, heavy data work
still runs in the coordinator process:

- DML workers rewrite parquet files inside the coordinator;
- ingestion and INSERT coalescing write parquet inside `CatalogWriteService`;
- compaction merges files and calls catalog commit methods from a coordinator
  thread;
- partition conversion, import and other administrative operations can move
  large datasets while holding coordinator resources.

The catalog can no longer perform parquet rewrites itself: doing so would put
large memory and I/O work back into the catalog process, which must remain a
light single-writer transaction authority.

A worker also cannot call catalog internals directly. It must receive a job,
do the physical work, and ask the catalog/transaction service to validate and
commit the prepared result. A crash at any point between reading inputs and
publishing the manifest must leave a recoverable state, not a half-visible
table.

## Decision

### Ownership

The catalog/transaction service owns:

- operation ids, durable job intent and the WAL;
- queued/running/prepared/committed state;
- leases and lease expiry;
- catalog version and manifest CAS validation;
- manifest commit and change-log insertion;
- final visibility through metadata publication;
- garbage-collection policy for replaced files.

A data worker owns:

- reading input parquet files;
- executing DuckDB/Arrow transformations;
- writing prepared parquet files into the job's staging directory;
- fsyncing files and the staging directory;
- reporting prepared files and row/byte metadata.

A data worker must not:

- open the catalog DB;
- update a manifest directly;
- write a catalog row;
- decide visibility;
- read arbitrary files outside the input/staging contract of its job;
- delete files owned by another operation.

### Worker classes

Jobs are grouped by resource class:

- **dml** — permanent `INSERT`/`UPDATE`/`DELETE` rewrites and insert batches;
- **ingest** — Arrow ingestion and import/export data preparation;
- **maintenance** — compaction, retention/GC, partition conversion and
  other bulk maintenance.

A worker is not created per operation. Each class uses a supervised pool with
its own CPU/memory/thread budget. The catalog service owns the durable queue;
the coordinator/resource manager owns process supervision and budgets.

### Message envelope

The catalog service and worker exchange versioned, typed messages. The common
envelope is:

```json
{
  "protocol": 1,
  "request_id": "unique-id",
  "op": "job | prepared | commit | abort | status",
  "payload": {}
}
```

Rules:

- protocol version is checked on every message;
- every job and prepared result carries an `operation_id`;
- retries are idempotent by `operation_id` and lease token;
- job payloads contain no live Python objects and no pickle;
- bulk ingestion uses Arrow IPC for the data stream, separate from the control
  envelope;
- all paths are server-selected staging paths; a worker cannot supply an
  arbitrary destination path.

### Lifecycle

1. **Submit.** The catalog service validates and records durable job intent in
   the WAL. The client receives an operation id.
2. **Dispatch.** A scheduler dispatches a job to a worker class with:
   - `operation_id`;
   - immutable job payload (target, input manifest/version, operation kind);
   - a lease token;
   - catalog/metadata version used as the input basis.
3. **Prepare.** The worker performs the heavy operation, writes unique staging
   files and fsyncs files plus the staging directory.
4. **Prepared.** The worker reports `prepared` with its `operation_id`,
   `lease_token`, file metadata and job-specific result payload. It does not
   update the catalog.
5. **Validate and commit.** The catalog service verifies:
   - the operation is current and not already committed;
   - the lease token is still valid;
   - the base manifest/catalog version still matches;
   - the prepared files belong to the operation's staging area and are synced;
   - the result preserves the operation's invariants (for example, a managed
     table keeps at least one file).
   It then renames files if required, commits the manifest and change-log entry
   atomically, and publishes the new catalog version.
6. **Finalize.** Only after commit may replaced files be deleted, by the owner
   of the lifecycle operation and after the configured grace period.
7. **Result.** The operation transitions to `committed` or `failed`; `WAIT` and
   operation-status queries observe that state.

A job whose result fails validation returns to a retryable state if the input
is still valid, otherwise it is failed with a structured error. A worker
cannot make a prepared result visible simply by returning it.

### Durable recovery rules

- The WAL record is durable before a job is acknowledged. If the catalog
  service restarts, it reloads queued/unfinished operations.
- A worker crash during prepare leaves its input manifest unchanged. Staged
  files are attributed to the operation id and can be removed after a lease
  timeout.
- A worker crash after prepare but before commit leaves only staged files; the
  job can be retried or cleaned up. No manifest references those files.
- A lost commit response is resolved by querying the operation id; the commit
  is idempotent. A duplicate prepared message must not apply the change twice.
- A commit validates the lease and base version. A stale worker cannot commit
  after another writer or compaction changed the manifest.
- A catalog service crash after commit preserves the committed WAL/change-log
  state. Replay must not re-apply an already committed operation.
- A worker must never delete a manifest-referenced file before the catalog
  commit; a successful commit is the point at which the old files may be
  scheduled for GC.

### Job-specific payloads

The concrete payloads are versioned per job kind:

- **dml**:
  - target table and partition;
  - base manifest/files and operation id;
  - statement/plan and user;
  - for a partition rewrite, expected files per partition;
  - result contains replacements with expected/new files and row/byte counts.
- **ingest**:
  - target table/schema, mode (`append`/`overwrite`);
  - data stream or prepared file input;
  - result contains new files, row/byte metadata and schema information;
  - table creation/provisioning remains a catalog commit operation, not a
    worker-side catalog write.
- **compaction**:
  - table/partition, source file list, target file size and staging path;
  - result contains merged file names and the source file list it replaces.
- **maintenance**:
  - retention/partition conversion/import/export parameters and input
    references;
  - result contains prepared files and the metadata changes to commit.

Exact field schemas are fixed in the data-write protocol module and follow-up
contracts. The common rule is that the worker returns data/file facts; the
catalog service derives and commits the final manifest.

## Visibility rules

A table is visible according to its manifest, not according to a worker's
staging files. A prepared file is not visible until the catalog commit. Readers
continue to use the old manifest while the worker prepares; after commit they
use the new manifest.

The metadata service learns the new catalog version through the change log.
The catalog version, manifest list and metadata snapshot must identify the same
state. A DML/WAIT success happens only after the commit and its catalog version
have been applied by the metadata service.

## Resource and failure boundaries

- DML, ingestion and maintenance workers are separate process classes. A
  worker OOM, native crash or timeout cannot crash the catalog/transaction
  service or the coordinator.
- The catalog service must remain responsive while workers run: it does not
  hold a lock while a worker reads, rewrites or fsyncs data.
- Leases bound concurrent writes to a table/partition. Lease renewal/expiry is
  part of the operation state and must be observable.
- The resource manager controls pool sizes, memory/thread budgets, restart
  policy and kill policy. A killed worker leaves the job recoverable from the
  WAL and staging state.
- The coordinator may expose job/worker telemetry, but must not interpret job
  payloads or pass result batches through itself.

## Migration slices

1. **Protocol module.** Add typed job/prepared/result messages and codecs with
   roundtrip and malformed-message tests.
2. **In-process write transaction.** Refactor DML/ingestion/compaction commit
   paths through the prepare/commit API while the service is still local.
3. **DML workers.** Move DML execution into a supervised worker pool; catalog
   service owns the durable queue and commit. Remove DML execution from
   coordinator threads.
4. **Ingestion workers.** Move Arrow-to-parquet conversion, table provisioning
   preparation and import data movement out of `CatalogWriteService`.
5. **Maintenance workers.** Move compaction, retention/GC and partition data
   movement into the maintenance pool.
6. **Hardening.** Failure injection, lease expiry, duplicate delivery, worker
   restart, disk-full and OOM tests.

## Non-goals

- Distributed transactions across nodes.
- Worker-side catalog writes or worker-side metadata publication.
- Replacing the parquet manifest format.
- Moving query execution into data workers (session workers remain separate).
- Solving reader leases/snapshot pinning, which remains a separate track.

## Open questions

- Exact WAL storage location/ownership: catalog service process or a dedicated
  write-coordinator process.
- Lease duration/renewal and how a lost worker is detected.
- The exact payload schema for each job kind.
- How a DML worker receives the metadata snapshot it needs for SQL rewriting.
- Whether ingestion table provisioning is a separate prepare step or part of
  the ingest commit.
- Staging directory layout and ownership of orphan cleanup.
- Worker pool sizing and priority between DML, ingestion and maintenance.

## References

- [ADR-0001: Target process architecture](0001-target-process-architecture.md)
- [ADR-0002: Catalog/transaction service contract](0002-catalog-transaction-service.md)
- [Architecture](../arch.md)
- [Storage Compatibility Contract](../ru/storage-compatibility-contract.md)
- [Typed data-write protocol](../../src/mdtpdb/catalog/write_protocol.py)
