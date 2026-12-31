# ADR-0002: Контракт catalog/transaction service

- **Статус:** Принято (частично реализовано)
- **Дата:** 2026-12-18
- **Зависит от:** [ADR-0001: Целевая процессная архитектура](0001-target-process-architecture.md)
- **Статус реализации:** текущая реализация описана в [Архитектуре](../arch.md); этот ADR фиксирует решение и его обоснование.

## Контекст

На момент принятия решения change log каталога, metadata read model и типизированные
codecs уже существовали, но писатель каталога всё ещё работал внутри координатора.
Протокольные mixins, DML, compaction и observability обращались к repository и
изменяемому графу каталога напрямую.

Перенос catalog-кода в дочерний процесс без типизированного контракта оставлял
бы риск второго соединения-писателя или неявного общего Python-графа. Нужна была
одна явная граница владения: catalog service — единственный писатель, metadata
service — read model, остальные процессы используют типизированные запросы и
получают неизменяемые результаты.

## Решение

Catalog/transaction service — единственный владелец:

- базы каталога DuckDB, write model, идентичностей и прав;
- версий каталога, change log/outbox и изменяющих каталог DDL;
- durable intent DML, WAL, очередей, leases и manifest commit;
- единственного авторитетного порядка commit каталога.

Он не владеет SQL-планированием и исполнением, session-local DuckDB, обработкой
parquet, session-facing metadata read model и клиентскими соединениями
протоколов.

Service предоставляет версионированный request/reply протокол поверх локального
IPC. Запрос содержит версию протокола, request id, имя операции и payload; ответ
содержит неизменяемый результат или стабильную ошибку. Catalog commands
используют типизированный command codec. Табличные результаты передаются через
Arrow; metadata и change sets — через версионированный JSON. Ни один процесс не
получает ссылку на изменяемую in-memory модель другого процесса; `pickle` не
пересекает границу.

Операции разделены по владению: catalog commands, identity и authorization,
control reads, data-write transactions и административные операции.
Data-write transactions принимают подготовленные файлы, а не строковые батчи:
catalog service проверяет leases, версии и manifest CAS и атомарно коммитит
результат.

Catalog service публикует закоммиченные change sets напрямую в metadata service.
Публикация и metadata resolve используют разные каналы. Commit каталога durable
до публикации; синхронный DDL успешен только при видимости соответствующей версии
через metadata service. Если публикация недоступна, результат — явное
pending/degraded состояние.

Catalog service владеет своим DuckDB-соединением и startup sequence: открыть и
проверить каталог, выполнить миграции, восстановить move-операции, загрузить
write model и опубликовать baseline snapshot/version. Failed catalog service не
заменяется fallback-писателем в родительском процессе.

## Последствия и текущий статус

Catalog service теперь работает как supervised-процесс, владеет базой каталога и
DML WAL/queue scheduler и публикует данные напрямую в metadata service. Часть
legacy/fallback catalog write paths всё ещё выполняет подготовку данных внутри
catalog-процесса; текущие детали и оставшиеся gaps — в
[Архитектуре](../arch.md).

Implementation slices и open questions исходного предложения закрыты или
перенесены в актуальную запись архитектуры; этот ADR не является вторым
описанием текущего состояния.

## Non-goals

- Multi-node catalog replication или распределённые транзакции.
- Замена DuckDB в качестве базы каталога.
- Перенос обработки parquet в catalog service.
- Слияние metadata read model с процессом записи каталога.
- Изменение SQL-поведения или on-disk формата в рамках этого решения.

## Ссылки

- [ADR-0001: Целевая процессная архитектура](0001-target-process-architecture.md)
- [Архитектура](../arch.md)
- [Storage Compatibility Contract](../storage-compatibility-contract.md)
- [Typed metadata codec](../../src/mdtpdb/catalog/metadata/codec.py)
- [Typed catalog command codec](../../src/mdtpdb/catalog/api/protocol.py)
