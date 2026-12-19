# ADR-0002: Catalog/transaction service contract

- **Status:** Proposed
- **Date:** 2026-12-18
- **Branch:** `feature/process-isolation`
- **Depends on:** [ADR-0001: Target process architecture](0001-target-process-architecture.md)
- **Changes runtime behavior:** no. This ADR fixes the API and ownership
  contract before the catalog process is moved out of the coordinator.

## Context

ADR-0001 establishes the target split: the coordinator owns sessions and
resources, the catalog/transaction service is the only catalog writer, and the
metadata service is the read model.

The current branch has already introduced:

- a durable `catalog_change_log` with a single catalog version;
- typed metadata snapshot and change-set codecs;
- a versioned metadata read model with incremental change-set application;
- separate metadata control and resolve channels.

The catalog writer itself is still in the coordinator. `CatalogService`, the
DuckDB catalog connection, the repository, user/role writes and data-write
coordination methods are still reached directly by protocol mixins, DML,
compaction and observability code.

Direct method calls are not a process boundary. Moving `CatalogService` into a
child process without a typed contract would invite one of two failures:

- the coordinator or a worker keeps a second writer connection to the catalog;
- a process boundary is simulated with an implicit shared Python graph or
  pickle payload, which cannot provide versioning, deadlines or clear failure
  semantics.

## Decision

### Ownership

The catalog/transaction service is the only owner of:

- the catalog DuckDB database;
- the catalog write model and object identities;
- permissions, roles and grants;
- catalog versions and the change log/outbox;
- catalog-mutating DDL and identity operations;
- DML queues, durable write intent, leases and manifest commits;
- the single authoritative ordering of catalog commits.

The service does **not** own:

- SQL planning or query execution;
- session-local DuckDB files or temporary tables;
- parquet rewrites, compaction data work or ingestion parsing;
- the session-facing metadata read model (owned by metadata service);
- client protocol connections.

The coordinator, gateways and data workers must not open the catalog DuckDB
database, import `MetadataObject.catalog` as a writer, or update catalog rows
directly.

### Catalog protocol

Control operations use a versioned request/reply protocol over local IPC.
Every envelope contains:

```json
{
  "protocol": 1,
  "request_id": "unique-id",
  "op": "operation-name",
  "payload": {}
}
```

Rules:

- protocol version is explicit and checked before dispatch;
- a request has a timeout and a caller-supplied `request_id`;
- retries are idempotent by operation/request id where the operation can be
  retried;
- errors return a stable error code and message; catalog errors keep their
  existing SQLSTATE/error mapping;
- catalog commands use the typed command codec in
  `mdtpdb.catalog.protocol`; no pickled command objects;
- tabular results use Arrow IPC; metadata/change sets use the versioned JSON
  schemas already introduced in the branch;
- no process receives a reference to another process's in-memory object graph.

### Operation classes

The API is intentionally split by ownership and failure semantics.

#### 1. Catalog commands

`execute` receives:

- one encoded catalog command (`CREATE DATABASE`, `CREATE SCHEMA`, `CREATE
  TABLE`, `REGISTER TABLE`, view/partition/ownership/grant commands, SHOW
  commands and related DDL);
- optional database hint and user;
- a request id.

It returns an Arrow table for SHOW-style results or a commit acknowledgement
with the new catalog version. The operation executes under the catalog write
lock and its catalog rows and change-log entry commit atomically.

CTAS promotion remains a two-phase operation:

- the session writes the result to staging;
- the catalog service performs `begin_promotion`/`finish_promotion` and commits
  the final manifest.

#### 2. Identity and authorization

The following operations are owned by the catalog service, because they write
catalog state or are needed for authorization:

- user creation/update and password verification/change;
- superuser and must-change-password checks;
- role creation/drop and role membership;
- grants/default privileges and ownership checks;
- read-only authorization checks used by a gateway before dispatch.

Authentication remains catalog-owned; gateways and workers consume its answers.
A worker must not decide ownership or privileges from a stale local mutable
catalog graph.

#### 3. Control reads

The catalog service exposes read-only operations for control-plane needs, for
example:

- current committed catalog version;
- ordered change sets after a version;
- table existence and create-access checks used before dispatching a CTAS or
  DML job;
- the catalog-derived rows needed to assemble `mdp.*` system views.

These reads return immutable values/tables for one request. They do not expose
the mutable write model or a long-lived database connection.

#### 4. Data-write transactions

The catalog service owns the transaction boundary, but not the physical data
work. A data worker:

1. receives an immutable job specification and a manifest/snapshot version;
2. obtains a lease through the catalog service;
3. writes staging parquet files and fsyncs them;
4. reports `prepared` with an `operation_id` and file manifest;
5. waits for the catalog service to validate lease/version/CAS and commit.

The catalog service commits the manifest and the change-log entry atomically.
It does not accept row batches as its public data-plane protocol; ingestion and
DML must produce staged files first. This keeps parquet processing and memory
pressure out of the catalog process.

#### 5. Administrative operations

Metadata backup, import planning and partition data movement are initiated
through the catalog service but any bulk data read/write is executed by a data
worker. The catalog service records intent, validates the result and performs
the final metadata commit.

### Metadata publication

The catalog/transaction service publishes committed change sets directly to the
metadata service; the coordinator is no longer the publisher.

The metadata service owns the read model and applies changes in version order.
Publication and resolve remain separate channels. Full snapshot publication is
only a baseline/resynchronization path, not the normal per-DDL path.

A catalog commit is durable before publication. A client-visible synchronous
DDL success requires the corresponding catalog version to be applied by the
metadata service; if publication is unavailable, the result is explicit
pending/degraded state, not silent success. This follows the contract in
ADR-0001.

### Process lifecycle and readiness

The catalog process owns its own DuckDB connection and startup sequence:

1. open and validate the catalog DB;
2. ensure schema migration and metadata tables;
3. recover pending moves;
4. load the catalog write model;
5. start serving the catalog protocol;
6. publish the baseline snapshot/version to metadata service.

The coordinator and gateways do not accept catalog writes until the catalog
service reports ready. The metadata service may start before or after the
catalog service; on startup it must be able to accept a baseline snapshot and
then catch up from the change log.

A catalog service restart must not be replaced by a local parent fallback. If
the service is unavailable, writes and control reads fail clearly; the metadata
read model may continue serving the last published snapshot subject to the
version contract.

## Implementation slices

Each slice must be independently testable and keep a single writer.

1. **Protocol and adapter.** Finish the typed catalog command codec and add a
   `CatalogClient` request/reply facade. First run the service in-process behind
   the facade so existing tests prove the contract without changing ownership.
2. **Identity/DDL/control reads.** Route user, role, grant and DDL command
   callers through the facade. Remove direct user/repository and
   `MetadataObject.catalog` writes from coordinator code.
3. **Data-write coordination.** Route DML, compaction, ingestion and CTAS
   promotion commit/lease operations through the service. Move parquet work
   into data workers; catalog methods accept prepared staging results.
4. **Process extraction.** Start the catalog service in a child process, move
   the DuckDB connection/repository into it, remove the coordinator's database
   connection and local write model, and verify startup/shutdown/restart.
5. **Cleanup.** Remove remaining direct metadata/repository references from
   gateways and coordinator; keep only session/resource ownership there.

Detailed message payloads for identity operations and data-write transactions
will be fixed in follow-up ADRs. They must follow the ownership and transport
rules above.

## Non-goals

- Multi-node catalog replication or distributed transactions.
- Replacing DuckDB for the catalog database.
- Moving parquet data work into the catalog service.
- Merging the metadata read model into the catalog write process.
- Changing SQL behavior or the on-disk format as part of this contract.

## Open questions

- Whether DDL request idempotency is persisted in the catalog DB or in a
  separate request ledger.
- The exact read API for `mdp.*` system views vs returning prepared Arrow
  tables from the catalog service.
- Whether authentication returns short-lived tokens from the catalog service
  or gateways keep a session token issued by the coordinator.
- The transport implementation of the local catalog protocol: ZeroMQ, local
  sockets or another IPC; the envelope and ownership rules are fixed, the
  transport is an implementation detail.
- How catalog service readiness is reported to the supervisor and health
  endpoints.

## References

- [ADR-0001: Target process architecture](0001-target-process-architecture.md)
- [Architecture](../arch.md)
- [Storage Compatibility Contract](../ru/storage-compatibility-contract.md)
- [Typed metadata codec](../../src/mdtpdb/catalog/metadata/codec.py)
- [Typed catalog command codec](../../src/mdtpdb/catalog/api/protocol.py)
