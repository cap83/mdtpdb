# Architecture Decision Records

Архитектурные решения, определяющие процессную модель MDTPDB, владение
состоянием, storage/persistence-контракты и протоколы между компонентами.

| ADR | Статус | Решение |
|---|---|---|
| [ADR-0001: Целевая процессная архитектура](0001-target-process-architecture.md) | Принято (частично реализовано) | Координатор управляет сессиями и ресурсами; catalog/transaction и metadata read model вынесены отдельно; тяжёлая работа выполняется в пулах worker'ов через prepare/commit. |
| [ADR-0002: Контракт catalog/transaction service](0002-catalog-transaction-service.md) | Принято (частично реализовано) | Типизированный протокол команд, control reads и data-write transactions; catalog service — единственный писатель каталога, metadata service — read model. |
| [ADR-0003: Протокол data-write transaction](0003-data-write-transaction-protocol.md) | Принято (частично реализовано) | Durable job/lease/prepare/commit граница между catalog service и data workers. |

ADR фиксируют принятые решения и мотивацию. Где указано, реализация частичная;
авторитетное описание текущей реализации — в [Архитектуре](../arch.md).
Implementation plans и open questions здесь не поддерживаются и не должны
восприниматься как второе описание текущего состояния.
