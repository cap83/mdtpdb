# Architecture decision records

Architecture decisions that shape MDTPDB's process model, ownership,
state/persistence contracts and cross-component protocols.

| ADR | Status | Decision |
|---|---|---|
| [ADR-0001: Target process architecture](0001-target-process-architecture.md) | Proposed | Coordinator manages sessions/resources; catalog/transaction and metadata read model are separate; data work runs in worker pools with prepare/commit. |
| [ADR-0002: Catalog/transaction service contract](0002-catalog-transaction-service.md) | Proposed | Typed command/control/data-write protocol; catalog service is the single catalog writer; metadata service is the read model. |
| [ADR-0003: Data-write transaction protocol](0003-data-write-transaction-protocol.md) | Proposed | Durable job/lease/prepare/commit boundary between catalog service and data workers. |

The ADRs describe target decisions even when they are not yet implemented. The
current implemented architecture remains in [Architecture](../arch.md). The
runtime behavior does not change just because an ADR is proposed.
