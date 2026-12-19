# ADR-0003: Протокол data-write transaction

- **Статус:** Proposed
- **Дата:** 2026-12-18
- **Ветка:** `feature/process-isolation`
- **Зависит от:** [ADR-0001](0001-target-process-architecture.md),
  [ADR-0002](0002-catalog-transaction-service.md)
- **Изменяет runtime-поведение:** нет. ADR задаёт контракт для выноса
  DML, ingestion и maintenance data work из координатора.

## Контекст

Catalog/transaction service владеет catalog commit и change log. Metadata
service владеет session-facing read model. Но тяжёлая работа с данными всё
ещё выполняется в процессе координатора:

- DML workers переписывают parquet-файлы внутри координатора;
- ingestion и INSERT coalescing пишут parquet внутри `CatalogWriteService`;
- compaction склеивает файлы и вызывает catalog commit из потока координатора;
- partition conversion, import и другие административные операции могут
  перемещать большие данные, занимая ресурсы координатора.

Каталог больше не должен сам переписывать parquet: иначе большая работа с
памятью и I/O снова окажется в процессе каталога, который должен оставаться
лёгким single-writer transaction authority.

Worker также не может напрямую вызывать внутренности каталога. Он должен
получить job, выполнить физическую работу и попросить catalog/transaction
service проверить и закоммитить подготовленный результат. Падение в любой точке
между чтением входов и публикацией manifest должно оставлять восстановимое
состояние, а не полувидимую таблицу.

## Решение

### Владение

Catalog/transaction service владеет:

- operation id, durable job intent и WAL;
- состояниями queued/running/prepared/committed;
- leases и сроком их действия;
- версией каталога и проверкой manifest CAS;
- manifest commit и вставкой записи в change log;
- финальной видимостью через публикацию metadata;
- политикой GC для заменённых файлов.

Data worker владеет:

- чтением входных parquet-файлов;
- выполнением DuckDB/Arrow преобразований;
- записью подготовленных parquet-файлов в staging-каталог job'а;
- fsync файлов и staging-каталога;
- сообщением prepared-файлов и метаданных rows/bytes.

Data worker **не должен**:

- открывать catalog DB;
- напрямую обновлять manifest;
- записывать строку каталога;
- решать видимость;
- читать произвольные файлы вне input/staging-контракта своего job'а;
- удалять файлы, принадлежащие другой операции.

### Классы worker'ов

Jobs группируются по классам ресурсов:

- **dml** — переписывание permanent `INSERT`/`UPDATE`/`DELETE` и insert-
  батчи;
- **ingest** — Arrow ingestion и подготовка данных для import/export;
- **maintenance** — compaction, retention/GC, partition conversion и другая
  массовая maintenance-работа.

Worker не создаётся на каждую операцию. Каждый класс использует
supervised-пул со своим бюджетом CPU/памяти/потоков. Catalog service владеет
durable queue; координатор/resource manager владеет supervision процессов и
бюджетами.

### Envelope сообщений

Catalog service и worker обмениваются версионируемыми типизированными
сообщениями. Общий envelope:

```json
{
  "protocol": 1,
  "request_id": "unique-id",
  "op": "job | prepared | commit | abort | status",
  "payload": {}
}
```

Правила:

- версия протокола проверяется в каждом сообщении;
- у каждого job и prepared-результата есть `operation_id`;
- повторы идемпотентны по `operation_id` и lease token;
- payload jobs не содержит live Python objects и pickle;
- для bulk ingestion используется Arrow IPC, отдельно от control envelope;
- все пути — выбранные сервером staging-пути; worker не может передать
  произвольный destination path.

### Lifecycle

1. **Submit.** Catalog service проверяет job и записывает durable job intent в
   WAL. Клиент получает operation id.
2. **Dispatch.** Scheduler отправляет job в класс worker'ов с:
   - `operation_id`;
   - неизменяемым job payload (цель, input manifest/version, kind);
   - lease token;
   - версией каталога/metadata, использованной как input basis.
3. **Prepare.** Worker выполняет тяжёлую операцию, пишет уникальные staging-
   файлы и делает fsync файлов и staging-каталога.
4. **Prepared.** Worker сообщает `prepared` с `operation_id`, `lease_token`,
   file metadata и job-specific payload. Каталог он не обновляет.
5. **Validate and commit.** Catalog service проверяет:
   - операция актуальна и ещё не закоммичена;
   - lease token всё ещё действителен;
   - base manifest/версия каталога всё ещё совпадает;
   - prepared-файлы принадлежат staging-области операции и синхронизированы;
   - результат сохраняет инварианты операции (например, у managed-таблицы
     остаётся хотя бы один файл).
   Затем он переименовывает файлы при необходимости, атомарно коммитит
   manifest и change-log entry и публикует новую версию каталога.
6. **Finalize.** Только после commit заменённые файлы могут быть удалены
   владельцем lifecycle-операции и после настроенного grace-периода.
7. **Result.** Операция переходит в `committed` или `failed`; `WAIT` и запросы
   статуса видят это состояние.

Job, чей результат не прошёл проверку, возвращается в retryable state, если
вход всё ещё актуален; иначе операция фейлится со структурированной ошибкой.
Worker не может сделать prepared-результат видимым просто потому, что вернул
его.

### Правила durable recovery

- Запись WAL durable до подтверждения job. После рестарта catalog service
  перечитывает queued/unfinished операции.
- Падение worker во время prepare не меняет input manifest. Staging-файлы
  привязаны к operation id и могут быть удалены после expiry lease.
- Падение worker после prepare, но до commit оставляет только staged-файлы;
  job может быть повторён или очищен. Manifest на эти файлы не ссылается.
- Потерянный ответ commit разрешается запросом по operation id; commit
  идемпотентен. Повторное prepared-сообщение не должно применить изменение
  дважды.
- Commit проверяет lease и base version. Устаревший worker не может закоммитить
  изменение после того, как другой писатель или compaction изменил manifest.
- Падение catalog service после commit сохраняет закоммиченное состояние
  WAL/change log. Replay не должен повторно применить уже закоммиченную
  операцию.
- Worker не должен удалять файл, на который ссылается manifest, до catalog
  commit; успешный commit — точка, после которой старые файлы можно отправить
  в GC.

### Job-specific payloads

Конкретные payload'ы версионируются по kind:

- **dml**:
  - целевая таблица и partition;
  - base manifest/files и operation id;
  - statement/plan и user;
  - для partition rewrite — ожидаемые файлы каждой партиции;
  - результат содержит replacements с expected/new files и rows/bytes.
- **ingest**:
  - целевая таблица/schema, mode (`append`/`overwrite`);
  - data stream или prepared file input;
  - результат содержит новые файлы, row/byte metadata и information о schema;
  - создание таблицы/подготовка остаётся операцией catalog commit, а не
    записью в каталог со стороны worker'а.
- **compaction**:
  - таблица/partition, список source-файлов, target file size и staging path;
  - результат содержит merged-файлы и список source-файлов, которые они
    заменяют.
- **maintenance**:
  - параметры retention/partition conversion/import/export и input
    references;
  - результат содержит prepared-файлы и metadata-изменения для commit.

Точные схемы полей фиксируются в data-write protocol module и следующих
контрактах. Общее правило: worker возвращает факты о данных и файлах;
catalog service выводит и коммитит финальный manifest.

## Правила видимости

Таблица видима по manifest, а не по staging-файлам worker'а. Prepared-файл не
видим до catalog commit. Читатели продолжают использовать старый manifest,
пока worker готовит данные; после commit — новый.

Metadata service узнаёт новую версию каталога через change log. Версия
каталога, список manifest и metadata snapshot должны идентифицировать одно
состояние. Успех DML/WAIT наступает только после commit и применения этой
версии каталога metadata service.

## Границы ресурсов и отказов

- DML, ingestion и maintenance workers — разные классы процессов. OOM,
  native crash или timeout worker'а не могут уронить catalog/transaction
  service или координатор.
- Catalog service должен оставаться отзывчивым, пока worker'ы работают: он не
  держит lock, пока worker читает, переписывает или делает fsync данных.
- Leases ограничивают конкурентную запись в таблицу/partition. Продление и
  expiry lease — часть состояния операции; они должны быть наблюдаемыми.
- Resource manager управляет размерами пулов, бюджетами памяти/потоков,
  restart policy и kill policy. Убитый worker оставляет job восстановимым по
  WAL и staging-состоянию.
- Координатор может предоставлять job/worker telemetry, но не должен
  интерпретировать job payload'ы и пропускать result batches через себя.

## Срезы миграции

1. **Protocol module.** Добавить типизированные job/prepared/result сообщения и
   codec с тестами roundtrip и malformed-сообщений.
2. **In-process write transaction.** Перевести DML/ingestion/compaction commit
   path на prepare/commit API, пока сервис ещё локальный.
3. **DML workers.** Перенести исполнение DML в supervised worker pool;
   catalog service владеет durable queue и commit. Убрать DML execution из
   потоков координатора.
4. **Ingestion workers.** Вынести Arrow-to-parquet conversion, подготовку
   table provisioning и import data movement из `CatalogWriteService`.
5. **Maintenance workers.** Перенести compaction, retention/GC и partition
   data movement в maintenance pool.
6. **Hardening.** Failure injection, lease expiry, duplicate delivery, worker
   restart, disk-full и OOM tests.

## Non-goals

- Распределённые транзакции между узлами.
- Catalog writes или metadata publication со стороны worker'а.
- Замена parquet manifest-формата.
- Перенос исполнения запросов в data workers (session workers остаются
  отдельными).
- Решение reader leases/snapshot pinning — отдельное направление.

## Открытые вопросы

- Точное расположение/владение WAL: процесс catalog service или отдельный
  write-coordinator.
- Срок lease/продление и способ обнаружения потерянного worker'а.
- Точная схема payload'а каждого job kind.
- Как DML worker получает metadata snapshot, нужный для SQL rewriting.
- Является ли provisioning таблицы при ingestion отдельным prepare-шагом или
  частью ingest commit.
- Layout staging-каталогов и владелец очистки orphan-файлов.
- Размеры пулов и приоритеты между DML, ingestion и maintenance.

## Ссылки

- [ADR-0001: Целевая процессная архитектура](0001-target-process-architecture.md)
- [ADR-0002: Контракт catalog/transaction service](0002-catalog-transaction-service.md)
- [Архитектура](../arch.md)
- [Storage Compatibility Contract](../storage-compatibility-contract.md)
- [Типизированный data-write protocol](../../../src/mdtpdb/catalog/write_protocol.py)
