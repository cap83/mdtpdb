# ADR-0003: Data-write transaction protocol

- **Status:** Accepted (partially implemented)
- **Date:** 2026-12-18
- **Depends on:** [ADR-0001](0001-target-process-architecture.md),
  [ADR-0002](0002-catalog-transaction-service.md)
- **Implementation status:** current implementation is described in [Architecture](../arch.md); this ADR records the decision and its rationale.

## Context

At the time of this decision, the catalog service was becoming the single
catalog writer, but DML rewrites, ingestion preparation, compaction and
administrative data movement still used coordinator code and direct catalog
write helpers. That conflicted with the goal of keeping the catalog service
light and giving heavy data work an isolated failure domain.

A data worker could not call catalog internals directly: it needed a durable
job, a staging contract and a catalog validation/commit step so a crash could
not leave a partially visible table.

## Decision

The catalog/transaction service owns operation ids, durable job intent and the
WAL, queued/running/prepared/committed state, leases, catalog versions and
manifest CAS, manifest commit, change-log insertion, visibility through
metadata publication and GC policy.

Data workers own reading input parquet, executing DuckDB/Arrow
transformations, writing prepared parquet files, fsyncing files and staging
directories, and reporting file/row/byte facts. A worker must not open the
catalog database, update a manifest or decide visibility.

Workers are grouped into resource classes:

- **dml** — permanent INSERT/UPDATE/DELETE and insert batches;
- **ingest** — Arrow ingestion and import/export preparation;
- **maintenance** — compaction, retention/GC, partition conversion and bulk
  maintenance.

Data-write messages use a versioned typed envelope with a protocol version, a
request id, an operation name and a payload. Jobs and prepared results carry an
`operation_id`; retries are idempotent by operation id and lease token; no
`pickle` or live Python object crosses a process boundary. Bulk ingestion uses
Arrow IPC separately from the control envelope. Paths are selected by the
server; a worker cannot choose an arbitrary destination.

The operation lifecycle is:

1. **Submit:** the catalog service validates the request, records durable intent
   and returns an operation id.
2. **Dispatch:** a scheduler gives a worker the operation id, immutable job
   payload, lease token and base catalog/manifest version.
3. **Prepare:** the worker performs the data work and writes/fsyncs unique
   staging files.
4. **Prepared:** the worker reports the operation id, lease token, file facts
   and result payload without touching the catalog.
5. **Validate and commit:** the catalog service checks operation state, lease,
   base version, files and invariants, then commits the manifest and
   change-log entry atomically and publishes the new version.
6. **Finalize:** only after commit may old files be deleted, after the
   configured grace period.
7. **Result:** `WAIT` and status queries observe committed or failed state.

Recovery follows the same commit boundary. WAL intent is durable before
acknowledgement. A worker crash before prepare leaves the input manifest
unchanged; a crash after prepare but before commit leaves only staged files; a
lost commit response is resolved by operation id; a duplicate prepared message
must not apply twice; a stale worker cannot commit after another writer changed
the manifest. A successful catalog commit is the point at which old files may be
scheduled for removal.

A table is visible according to its manifest, not staging files. The metadata
service learns the new version through the change log, and a DML/WAIT success
requires both the catalog commit and its version to be applied by the metadata
service.

## Consequences and current status

DML, ingestion and compaction work is largely in dedicated workers, and the
catalog service owns the durable queue and commit boundary. Some legacy/fallback
ingestion and catalog write paths remain; current implementation details and
remaining gaps are in [Architecture](../arch.md).

Migration slices and open questions from the original proposal have been
resolved or moved into the current architecture record; this ADR is not a
second current-state description.

## Non-goals

- Distributed transactions across nodes.
- Worker-side catalog writes or worker-side metadata publication.
- Replacing the parquet manifest format.
- Moving query execution into data workers; session workers remain separate.

## References

- [ADR-0001: Target process architecture](0001-target-process-architecture.md)
- [ADR-0002: Catalog/transaction service contract](0002-catalog-transaction-service.md)
- [Architecture](../arch.md)
- [Storage Compatibility Contract](../storage-compatibility-contract.md)
- [Typed data-write protocol](../../src/mdtpdb/catalog/write_protocol.py)
