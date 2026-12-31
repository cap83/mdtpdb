# ADR-0002: Catalog/transaction service contract

- **Status:** Accepted (partially implemented)
- **Date:** 2026-12-18
- **Depends on:** [ADR-0001: Target process architecture](0001-target-process-architecture.md)
- **Implementation status:** current implementation is described in [Architecture](../arch.md); this ADR records the decision and its rationale.

## Context

At the time of this decision, the catalog change log, metadata read model and
typed codecs existed, but the catalog writer still ran inside the coordinator.
Protocol mixins, DML, compaction and observability code reached the repository
and mutable catalog graph directly.

Moving catalog code into a child process without a typed contract would have
left the risk of a second writer connection or an implicit shared Python object
graph. The project needed one explicit ownership boundary: the catalog service
is the only writer; the metadata service is the read model; other processes use
typed requests and receive immutable results.

## Decision

The catalog/transaction service is the sole owner of:

- the catalog DuckDB database, write model, identities and permissions;
- catalog versions, the change log/outbox and catalog-mutating DDL;
- DML durable intent, WAL, queues, leases and manifest commits;
- the single authoritative ordering of catalog commits.

It does not own SQL planning or execution, session-local DuckDB files, parquet
processing, the session-facing metadata read model or client protocol
connections.

The service exposes a versioned request/reply protocol over local IPC. Requests
carry a protocol version, request id, operation name and payload; replies carry
immutable results or stable errors. Catalog commands use the typed command
codec. Tabular results use Arrow; metadata and change sets use versioned JSON.
No process receives a reference to another process's mutable in-memory model,
and no `pickle` crosses the boundary.

Operations are divided by ownership: catalog commands, identity and
authorization, control reads, data-write transactions and administrative
operations. Data-write transactions accept prepared files, not row batches:
the catalog service validates leases, versions and manifest CAS and commits the
result atomically.

The catalog service publishes committed change sets directly to the metadata
service. Publication and metadata resolution use separate channels. A catalog
commit is durable before publication; synchronous DDL success requires the
corresponding catalog version to be visible through the metadata service. If
publication is unavailable, the result is explicit pending/degraded state.

The catalog service owns its DuckDB connection and startup sequence: open and
validate the catalog, run migrations, recover moves, load the write model and
publish a baseline snapshot/version. A failed catalog service is not replaced
by a parent-side fallback writer.

## Consequences and current status

The catalog service now runs as a supervised process, owns the catalog database
and DML WAL/queue scheduler, and publishes directly to the metadata service.
Some legacy/fallback catalog write paths still perform data preparation inside
the catalog process; current implementation details and remaining gaps are in
[Architecture](../arch.md).

Implementation slices and open questions from the original proposal have been
resolved or moved into the current architecture record; this ADR is not a
second current-state description.

## Non-goals

- Multi-node catalog replication or distributed transactions.
- Replacing DuckDB for the catalog database.
- Moving parquet data work into the catalog service.
- Merging the metadata read model into the catalog write process.
- Changing SQL behavior or the on-disk format as part of this decision.

## References

- [ADR-0001: Target process architecture](0001-target-process-architecture.md)
- [Architecture](../arch.md)
- [Storage Compatibility Contract](../storage-compatibility-contract.md)
- [Typed metadata codec](../../src/mdtpdb/catalog/metadata/codec.py)
- [Typed catalog command codec](../../src/mdtpdb/catalog/api/protocol.py)
