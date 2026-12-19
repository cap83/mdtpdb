# ADR-0001: Target process architecture for control plane and data plane

- **Status:** Proposed
- **Date:** 2026-12-18
- **Branch:** `feature/process-isolation`
- **Scope:** process boundaries, state ownership, communication contracts and
  failure semantics.
- **Changes runtime behavior:** no. This ADR describes the target architecture
  and the order of implementation; current code keeps its current behavior.

## Context

MDTPDB currently runs one coordinator process, one metadata-service process,
and one session worker process per logical session. Session workers own their
DuckDB engines, while the coordinator owns the catalog, the PG and Flight
frontends, permanent DML, compaction, ingestion and background maintenance.

The heavy parts of the current architecture share the coordinator's memory,
CPU and crash domain:

- DML queue workers and the DML executor rewrite parquet files inside the
  coordinator process;
- compaction is a background thread in the coordinator process;
- Flight ingestion and catalog data operations can read and rewrite parquet
  data inside the coordinator process;
- partition conversion, import and export perform data movement in catalog
  code;
- catalog publication serializes the full metadata catalog from the
  coordinator and sends it synchronously to the metadata service while holding
  a catalog/server lock.

A DML job, compaction run, ingestion or metadata publication can therefore
consume coordinator memory, block control operations or crash the whole
server. This is incompatible with the requirement that the main process only
manages sessions and resources and that heavy work be isolated and
resource-controlled.

The current metadata service is a read-only published snapshot consumer. It is
not an on-demand cache, but the coordinator still builds and serializes the
whole snapshot for every publication. Snapshot materialization belongs to the
read model, not to the write-side coordinator.

## Decision drivers

- **Fault containment:** an OOM, crash, pathological operation or runaway
  native library in one execution class must not take down the coordinator,
  other sessions or unrelated data operations.
- **Resource management:** memory, CPU, threads and I/O must be attributable
  and limitable per worker class, with explicit priorities and restart policy.
- **Single ownership:** every piece of durable or in-memory state has exactly
  one owner. No component is a hidden second writer.
- **Recoverability:** durable intent is written before acknowledging work;
  retries are idempotent; a crash does not leave a manifest referencing an
  incomplete or missing file.
- **Explicit contracts:** process boundaries use versioned, typed messages,
  deadlines and explicit error semantics. No `pickle` across architectural
  boundaries.
- **Correct visibility:** clients see either a complete catalog version or a
  clear pending/degraded state; they never see a partially applied catalog or
  a silently stale success.

## Decision

### Process classes and ownership

| Component | Process class | Owns | Must not own or do |
|---|---|---|---|
| Coordinator | control process | session registry, session lifecycle, resource manager, worker supervisor, health and aggregate telemetry | DuckDB, catalog DB, parquet data, SQL execution, DML/ingestion/compaction work |
| PostgreSQL gateway | protocol process | PostgreSQL wire protocol, authentication handshake, session binding, result streaming to PostgreSQL clients | catalog DB, parquet writes, SQL execution |
| Arrow Flight gateway | protocol process | Flight protocol, login/tickets, Arrow streaming, streaming ingestion transport | catalog DB, parquet writes, SQL execution |
| Catalog/transaction service | control/transaction process | metadata catalog, catalog DuckDB DB, permissions, versions, change log/outbox, WAL, write queues, leases, manifest commits | parquet rewrites, query execution, full metadata publication serialization |
| Metadata service | read-model process | immutable catalog snapshots, per-query metadata subsets, snapshot versions, catch-up from change log | catalog DB access, DDL, data files, on-demand cache fills |
| Session workers | execution process per session | session-local DuckDB, query execution, temporary tables, result batches | catalog DB, shared manifests, WAL, shared file ownership |
| Data workers | execution pools | DML rewrites, ingestion staging, compaction/retention/GC, import/export/partition data movement | catalog DB writes, final manifest commit, WAL ownership |
| Storage | filesystem | catalog DB, parquet data, manifests, WAL, session DB files, staging files | client protocol or policy decisions |

The coordinator is a supervisor and resource manager, not an execution engine.
It may observe process health and enforce budgets, but it does not inspect SQL,
execute a DuckDB query, read parquet or own catalog data.

The catalog/transaction service is the single writer of the metadata catalog.
Data workers prepare files and return a result; the catalog/transaction service
validates the lease, version and manifest CAS, then commits. This preserves the
single-writer model while moving heavy data work out of the coordinator.

The metadata service is a separate failure and resource domain. It receives
committed catalog changes, never opens the catalog DB, and builds immutable
snapshots used by session workers. It is a published read model, not an LRU
cache and not a second catalog writer.

### State ownership and invariants

- The catalog/transaction service is the only owner of the catalog DuckDB
  database, the in-memory write model, catalog versions, DML WAL, job queues,
  leases and manifest commits.
- The metadata service is the only owner of session-facing snapshot objects
  and per-query metadata subsets.
- The coordinator is the only owner of session records, worker handles and
  resource budgets.
- Session workers own their session-local DuckDB files and temporary state.
- Data workers own only their staging directories and files identified by
  `operation_id`; staging files become visible only after publication of a
  catalog manifest by the catalog/transaction service.
- No process other than the catalog/transaction service opens the catalog DB in
  write mode. No worker connects to the catalog DB as a writer.
- A data worker never holds a catalog lock. Locks are acquired only by the
  catalog/transaction service for short metadata operations.
- No component holds a lock while waiting for a worker, transferring data over
  IPC, running a DuckDB scan or performing a large serialization.

### Catalog commits, change log and metadata publication

Each catalog transaction that changes committed state writes both:

1. the catalog changes in the catalog DuckDB transaction; and
2. an ordered change-log/outbox record for that catalog version.

The catalog/transaction service dispatches the committed change set to the
metadata service. The metadata service applies versions in order, constructs or
updates its immutable snapshot and publishes it atomically. A snapshot version
identifies a complete committed state.

The metadata service maintains the snapshot as the read model. It rebuilds from
a checkpoint/change log after restart and catches up from the catalog/transaction
service if it has missed versions. It does not request a full serialized catalog
from the coordinator on every DDL.

Publication and metadata resolution are separate channels. Holding up
`resolve` while a new snapshot is being applied is not acceptable. The full
metadata catalog is never pickled from the coordinator as the publication
protocol.

A catalog mutation is durable when its DuckDB transaction commits. A
client-visible success for synchronous DDL requires the corresponding catalog
version to be applied and visible through the metadata service. If the durable
commit succeeded but publication did not, the operation is reported as
pending/degraded, never as a silent success. Retry uses the operation id and is
idempotent. This is the contract that the metadata rollback work must respect.

For an asynchronous permanent DML operation, the enqueue acknowledgement means
the job is durable in the WAL. Completion or `WAIT` success means the manifest
commit succeeded and the resulting catalog version was applied by the metadata
service.

### Data worker protocol

All data mutation uses a prepare/commit shape:

1. The catalog/transaction service validates the operation, records durable
   intent in the WAL and assigns an `operation_id` and a write lease.
2. A data worker receives an immutable job specification: target table and
   partition, input manifest version, operation id, lease token and relevant
   metadata snapshot version.
3. The worker performs the heavy operation and writes output files into a
   unique staging directory. It fsyncs the files and directory before reporting
   `prepared`.
4. The catalog/transaction service validates the lease, snapshot version and
   manifest CAS under the catalog lock, commits the manifest and marks the
   operation complete.
5. Old files are removed only after the commit, by the owner of the lifecycle
   operation, and only after the configured grace period.

If a worker crashes before `prepared`, the job can be retried from durable
intent. If it crashes after staging but before commit, staged files are
orphaned and are removed by operation-id cleanup. If the commit succeeded but
the response was lost, retry checks the operation id and manifest state and
does not apply the change twice. The detailed protocol belongs in a subsequent
ADR and contract, but the prepare/commit boundary is fixed here.

### Session and query path

Gateways authenticate clients, keep protocol state and stream results. They
bind a client connection to a coordinator-managed session. Session workers
resolve metadata subsets through the metadata service, read committed parquet
files, execute in their own DuckDB and send result batches to the gateway. Query
result payloads do not pass through the coordinator.

The coordinator may carry control messages such as session create, cancel,
terminate, worker health and resource limits. It does not relay query batches
or inspect SQL.

### Resource management and supervision

The coordinator's resource manager owns resource budgets and supervision for
execution workers, including session workers and data-worker pools. It knows
worker classes, limits, current usage, health, restart policy and kill policy.
Job semantics, ordering and WAL remain owned by the catalog/transaction
service; job dispatch is not a data ownership boundary.

Execution workers are grouped by resource class, not one process per job:

- interactive: session workers;
- write: DML workers;
- ingestion: Flight ingestion/import workers;
- maintenance: compaction, retention, GC and partition data movement.

Limits must be enforceable at the OS level where supported (cgroups on Linux,
Job Objects on Windows) and observable per process. The coordinator must be
able to stop a worker without losing catalog correctness. A worker restart must
not imply replaying committed work or duplicating a committed operation.

### Failure model

- **Coordinator failure:** execution workers do not write catalog state. In-
  flight query results may fail, and clients reconnect through gateways. The
  catalog and metadata service can continue to serve read-only state without
  the coordinator.
- **Catalog/transaction service failure:** writes stop. No worker may commit
  independently. Metadata service can continue serving its last published
  snapshot; DDL/DML visibility is not silently advanced. Recovery replays
  durable WAL/outbox state and re-establishes the single writer.
- **Metadata service failure:** resolve becomes unavailable; writes may be
  durable but cannot be reported as visible success. After restart it catches
  up from a checkpoint/change log. There is no fallback to a live mutable
  catalog state.
- **Data worker failure:** only its job is lost or retried. The catalog remains
  consistent; staging cleanup and operation-id idempotency handle leftovers.
- **Gateway failure:** client connections drop. Sessions can be expired by the
  coordinator/reaper according to policy; no catalog or data correctness depends
  on gateway state.
- **Storage failure:** affected writes fail or are quarantined; a manifest must
  never reference a file that was not durably written. Recovery and backup
  procedures remain separate contracts.

### Communication and security

- IPC uses versioned, typed messages with explicit timeouts, correlation ids and
  idempotency keys. `pickle` is not used across process boundaries.
- Bulk result data uses Arrow IPC/shared buffers, not the control protocol.
- Service discovery and local endpoints are deployment details; the contract
  defines ownership, versioning and errors, not a private in-process object
  reference.
- Process boundaries are not a hard security boundary: workers still run under
  the server OS account. Authorization remains catalog-owned, and filesystem
  permissions remain part of the security boundary.
- A worker never receives arbitrary catalog DB credentials or a mutable
  reference to another process's catalog state.

## Non-goals

- Multi-node execution, replication, HA or automatic failover.
- Changing the parquet/manifest on-disk format as part of this ADR.
- Replacing DuckDB or parquet.
- Solving reader leases/snapshot pinning; that remains a separate design and
  implementation track, although catalog versions and leases must not make it
  harder.
- Redesigning the SQL surface or ownership semantics.
- Implementing this architecture in the current hardening release.

## Implementation order

Each step must be independently testable and must not change externally visible
SQL behavior unless the step is explicitly about a contract change.

0. **Target architecture and contracts (this ADR).** Agree on ownership,
   versioning, prepare/commit, failure semantics and test requirements.
1. **Catalog/transaction service and metadata read model.** Introduce the
   catalog process, transactional change log/outbox, versioned
   snapshot ownership and catch-up. Remove full catalog serialization from the
   coordinator and split publication from resolve.
2. **Data workers.** Move DML, compaction/retention/GC, ingestion and heavy
   partition/import/export data work into worker pools with the prepare/commit
   protocol. Keep WAL, leases and manifest commit in the catalog/transaction
   service.
3. **Gateways.** Move PostgreSQL and Flight protocol handling into gateway
   processes; session termination, cancellation and result streaming use the
   coordinator/session-worker contracts.
4. **Coordinator reduction and resource enforcement.** Remove the remaining
   data/catalog paths from the coordinator, add worker classes, supervision,
   quotas, restart/kill policy and per-process observability.
5. **Failure and recovery program.** Chaos/failure injection at every
   prepare/commit boundary, service restart, duplicate delivery, disk-full,
   OOM and timeout cases on Linux and Windows; update operational runbooks and
   the storage contract.

The branch may contain multiple reviewed steps, but no large refactor is merged
into `main` as part of the current release hardening work.

## Acceptance criteria for the target

- The coordinator process opens no DuckDB data/catalog connection and performs
  no parquet read/write.
- No heavy operation runs as a coordinator thread.
- The metadata service builds snapshots from committed change sets; the
  coordinator does not serialize the full metadata catalog on each publication.
- A catalog commit and its change-log entry are atomic.
- A manifest commit never references missing or unsynced data, and destructive
  operations are ordered after the metadata commit.
- A worker crash cannot corrupt catalog state; retries are idempotent.
- A failed metadata publication cannot produce a silent successful DDL/DML
  visibility response.
- Resource classes have enforceable limits and independent failure domains.
- Unit, integration and failure-injection tests cover the restart and duplicate
  delivery cases.

## Open questions

- Exact local transport for typed control messages (ZeroMQ, local sockets or
  another IPC) and the schema/versioning format.
- The precise queue/WAL placement inside the catalog/transaction service and
  whether a separate write scheduler is justified later by measurements.
- Snapshot retention policy and version-pinning semantics for in-flight
  queries.
- Session token validation and authentication responsibilities between
  gateways and the catalog/transaction service.
- Supervisor restart policy and graceful-shutdown ordering for data-worker
  pools.
- Backup/restore and restore-drill design under the new process boundaries.

## References

- [Architecture](../arch.md)
- [Storage Compatibility Contract](../ru/storage-compatibility-contract.md)
- [Metadata rollback vision](../ru/metadata-rollback-vision.md)
- [Reader pinning vision](../ru/reader-pinning-vision.md)
- [Resource governance vision](../ru/resource-governance-vision.md)
- [Roadmap](../../ROADMAP.md)
