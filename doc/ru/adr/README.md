# Architecture Decision Records

Архитектурные решения, определяющие процессную модель MDTPDB, владение
состоянием, storage/persistence-контракты и протоколы между компонентами.

| ADR | Статус | Решение |
|---|---|---|
| [ADR-0001: Целевая процессная архитектура](0001-target-process-architecture.md) | Proposed | Координатор управляет сессиями и ресурсами; catalog/transaction и metadata read model вынесены отдельно; тяжёлая работа выполняется в пулах worker'ов через prepare/commit. |
| [ADR-0002: Контракт catalog/transaction service](0002-catalog-transaction-service.md) | Proposed | Типизированный протокол команд, control reads и data-write transactions; catalog service — единственный писатель каталога, metadata service — read model. |
| [ADR-0003: Протокол data-write transaction](0003-data-write-transaction-protocol.md) | Proposed | Durable job/lease/prepare/commit граница между catalog service и data workers. |

ADR описывают целевые решения, в том числе ещё не реализованные. Текущая
реализованная архитектура остается в [Архитектуре](../arch.md). Статус Proposed
не меняет runtime-поведение.
