# Architecture decision records

Architecture decisions that shape MDTPDB's process model, ownership,
state/persistence contracts and cross-component protocols.

| ADR | Status | Decision |
|---|---|---|
| [ADR-0001: Target process architecture](0001-target-process-architecture.md) | Accepted (partially implemented) | Coordinator manages sessions/resources; catalog/transaction and metadata read model are separate; data work runs in worker pools with prepare/commit. |
| [ADR-0002: Catalog/transaction service contract](0002-catalog-transaction-service.md) | Accepted (partially implemented) | Typed command/control/data-write protocol; catalog service is the single catalog writer; metadata service is the read model. |
| [ADR-0003: Data-write transaction protocol](0003-data-write-transaction-protocol.md) | Accepted (partially implemented) | Durable job/lease/prepare/commit boundary between catalog service and data workers. |

These ADRs record accepted decisions and their rationale. Their implementation
status is partial where noted; the authoritative current implementation is
[Architecture](../arch.md). Implementation plans and open questions are not
maintained here and must not be treated as a second current-state description.
