# ADR-0001: Target process architecture for control plane and data plane

- **Status:** Accepted (partially implemented)
- **Date:** 2026-12-18
- **Scope:** process boundaries, state ownership, communication contracts and failure semantics.
- **Implementation status:** current implementation is described in [Architecture](../arch.md); this ADR records the decision and its rationale.

## Context

At the time of this decision, MDTPDB ran one coordinator process, one
metadata-service process and one session worker per logical session. Session
workers owned their DuckDB engines, while the coordinator also owned the
catalog, permanent DML, compaction, ingestion and maintenance work.

Heavy data operations therefore shared the coordinator's memory, CPU and crash
domain: a DML job, compaction run, ingestion or metadata publication could
consume coordinator memory, block control operations or crash the server. The
metadata service was a published read-model consumer, but the coordinator still
built and serialized the full catalog snapshot on each publication.

The project needed explicit process ownership: a control plane that manages
sessions and resources, a single catalog writer, an isolated read model, and
data-worker pools for heavy work.

## Decision

The target architecture separates processes by responsibility and failure
domain:

- **Coordinator:** session registry and lifecycle, resource budgets, worker
  supervision, health and aggregate telemetry. It does not open the catalog,
  read parquet data or execute SQL.
- **PostgreSQL and Flight gateways:** protocol handling, authentication
  handshakes, session binding and result streaming. They do not open the
  catalog or write parquet data.
- **Catalog/transaction service:** the single writer of the catalog database.
  It owns permissions, catalog versions, the change log/outbox, DML WAL and
  queues, leases and manifest commits.
- **Metadata service:** immutable catalog snapshots and per-query metadata
  subsets. It never opens the catalog database as a writer and catches up from
  committed change sets.
- **Session workers:** one process per session, owning the session-local
  DuckDB, temporary tables and result batches.
- **Data workers:** DML, ingestion, compaction/retention/GC,
  import/export and partition data movement. They write prepared or staged
  files and never write catalog metadata.
- **Storage:** filesystem ownership of the catalog database, parquet files,
  manifests, WAL, session databases and staging directories.

State ownership follows the same boundaries. The catalog service is the only
catalog writer; the metadata service is the only owner of session-facing
snapshots; session workers own session-local data; data workers own only their
staging/output files. No component holds a catalog lock while waiting for a
worker or performing bulk I/O.

Catalog commit and publication are separate operations. A catalog transaction
and its change-log entry commit atomically. The catalog service publishes
committed change sets to the metadata service, which applies them in version
order and publishes complete snapshots. Publication and metadata resolution use
separate channels. A catalog commit is durable before publication; a
synchronous DDL success requires the matching version to be visible through the
metadata service, otherwise the result is explicit pending/degraded state.

Data writes use a durable intent/lease/prepare/commit shape. The catalog service
records intent and assigns an operation id; a data worker reads the input,
writes and fsyncs staged output, and reports the prepared result. The catalog
service validates the lease, base version and manifest CAS, commits the new
manifest and change-log entry, and only then may old files be removed after the
grace period.

Failures are contained by process class. A coordinator failure does not corrupt
catalog state; catalog-service failure stops writes without a fallback writer;
metadata-service failure prevents silent visibility success while the catalog
remains durable; a data-worker failure affects only its job and leaves catalog
state unchanged; gateway failure affects client connections only. IPC uses
typed, versioned messages with deadlines and no `pickle`; bulk Arrow data uses
shared memory or direct worker IPC.

Resource classes for session, write, ingestion and maintenance workers have
enforceable OS-level limits where supported and observable per-process usage.
The coordinator supervises and replaces workers without losing catalog
correctness.

## Consequences and current status

The main process split is implemented: catalog and metadata services run in
supervised processes, gateways have their own process boundaries, and DML,
ingestion, compaction and merge work runs in worker pools. Current
implementation details are in [Architecture](../arch.md).

The target is still partially implemented. The coordinator still hosts the
permanent DML execution coordinator and legacy/fallback ingestion paths, and
some catalog write paths retain fallback data-processing code. Those remaining
paths are current implementation details and are tracked in [Architecture](../arch.md);
this ADR is not a second current-state description.

## Non-goals

- Multi-node execution, replication, HA or automatic failover.
- Changing the parquet/manifest on-disk format as part of this decision.
- Replacing DuckDB or parquet.
- Redesigning the SQL surface or ownership semantics.

## References

- [Architecture](../arch.md)
- [Storage Compatibility Contract](../storage-compatibility-contract.md)
- [Roadmap](../../ROADMAP.md)
