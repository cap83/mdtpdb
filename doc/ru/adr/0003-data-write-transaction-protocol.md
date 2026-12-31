# ADR-0003: Протокол data-write transaction

- **Статус:** Принято (частично реализовано)
- **Дата:** 2026-12-18
- **Зависит от:** [ADR-0001](0001-target-process-architecture.md),
  [ADR-0002](0002-catalog-transaction-service.md)
- **Статус реализации:** текущая реализация описана в [Архитектуре](../arch.md); этот ADR фиксирует решение и его обоснование.

## Контекст

На момент принятия решения catalog service становился единственным писателем
каталога, но DML-rewrites, подготовка ingestion, compaction и административное
перемещение данных всё ещё использовали код координатора и прямые catalog write
helpers. Это противоречило цели сделать catalog service лёгким и дать тяжёлой
работе отдельный failure domain.

Data worker не мог напрямую вызывать catalog internals: ему нужны durable job,
staging-контракт и шаг проверки/commit в каталоге, чтобы падение не оставляло
частично видимую таблицу.

## Решение

Catalog/transaction service владеет operation ids, durable job intent и WAL,
состоянием queued/running/prepared/committed, leases, версиями каталога и manifest
CAS, manifest commit, change-log insertion, видимостью через metadata publication
и GC policy.

Data workers владеют чтением входных parquet, выполнением DuckDB/Arrow
преобразований, записью подготовленных parquet-файлов, fsync файлов и staging
directories и сообщением file/row/byte facts. Worker не должен открывать базу
каталога, обновлять manifest или решать видимость.

Workers группируются в resource classes:

- **dml** — permanent INSERT/UPDATE/DELETE и insert batches;
- **ingest** — Arrow ingestion и подготовка import/export;
- **maintenance** — compaction, retention/GC, partition conversion и массовое
  обслуживание.

Data-write сообщения используют версионированный типизированный envelope с
версией протокола, request id, именем операции и payload. Jobs и prepared results
содержат `operation_id`; повторы идемпотентны по operation id и lease token; no
`pickle` or live Python object crosses a process boundary. Bulk ingestion
использует Arrow IPC отдельно от control envelope. Пути выбирает сервер; worker
не может выбрать произвольный destination.

Lifecycle операции:

1. **Submit:** catalog service проверяет запрос, записывает durable intent и
   возвращает operation id.
2. **Dispatch:** scheduler передаёт worker operation id, неизменяемый job payload,
   lease token и базовую версию каталога/manifest.
3. **Prepare:** worker выполняет работу с данными и пишет/fsync-ит уникальные
   staging-файлы.
4. **Prepared:** worker сообщает operation id, lease token, file facts и result
   payload, не изменяя каталог.
5. **Validate and commit:** catalog service проверяет состояние операции, lease,
   base version, файлы и инварианты, затем атомарно коммитит manifest и change
   log и публикует новую версию.
6. **Finalize:** только после commit старые файлы могут быть удалены, после
   настроенного grace period.
7. **Result:** `WAIT` и status queries наблюдают committed или failed state.

Recovery следует той же границе commit. WAL intent durable до подтверждения.
Падение worker до prepare оставляет input manifest неизменным; падение после
prepare, но до commit, оставляет только staged-файлы; потерянный commit response
разрешается по operation id; дубликат prepared message не должен применяться
дважды; устаревший worker не может закоммитить после изменения manifest другим
писателем. Успешный catalog commit — точка, после которой старые файлы могут быть
запланированы к удалению.

Таблица видима по своему manifest, а не по staging-файлам. Metadata service узнаёт
новую версию через change log, а DML/WAIT success требует и catalog commit, и
применения версии metadata service.

## Последствия и текущий статус

DML, ingestion и compaction в основном вынесены в отдельные workers, а catalog
service владеет durable queue и границей commit. Остаются некоторые
legacy/fallback ingestion и catalog write paths; текущие детали и gaps — в
[Архитектуре](../arch.md).

Migration slices и open questions исходного предложения закрыты или перенесены в
актуальную запись архитектуры; этот ADR не является вторым описанием текущего
состояния.

## Non-goals

- Распределённые транзакции между узлами.
- Worker-side catalog writes или worker-side metadata publication.
- Замена формата parquet manifest.
- Перенос query execution в data workers; session workers остаются отдельными.

## Ссылки

- [ADR-0001: Целевая процессная архитектура](0001-target-process-architecture.md)
- [ADR-0002: Контракт catalog/transaction service](0002-catalog-transaction-service.md)
- [Архитектура](../arch.md)
- [Storage Compatibility Contract](../storage-compatibility-contract.md)
- [Typed data-write protocol](../../src/mdtpdb/catalog/write_protocol.py)
