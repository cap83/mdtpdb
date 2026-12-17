# Vision: reader pinning и leases для активных читателей

**Статус:** черновик для обсуждения, 2026-12-17. Не утверждённый контракт и не
обещание сроков. Решения из раздела «Открытые вопросы» ещё не приняты.

## 1. Контекст

Сейчас MDTPDB разделяет parent-процесс и session-процессы:

- parent владеет каталогом, compaction, metadata service и файловыми
  операциями;
- session worker получает metadata subset через `metadata_service.resolve`,
  переписывает SQL в `read_parquet(...)` и выполняет запрос;
- `metadata_service.resolve()` уже возвращает номер snapshot, но текущий
  клиент забирает только metadata;
- parent видит жизненный цикл запроса (`begin_query`, `end_query`,
  generator), но не знает, какие управляемые таблицы и партиции читает
  запрос.

При этом:

- compaction удаляет старые parquet-файлы по `grace_seconds`, не проверяя
  активных читателей;
- `DROP`/`TRUNCATE` удаляют файлы после commit каталога, но без учёта
  читателей;
- `ALTER ... SET SCHEMA`/`DETACH` перемещают папку; активный читатель со
  старым snapshot может потерять путь;
- существующие partition leases относятся к DML/DDL и не пиннят читателей;
- `catalog_move` защищает move-операции от падений, но не от активных
  читателей.

## 2. Гарантии, которые хотим получить

1. Запрос, начавший чтение snapshot, должен дочитать его, даже если
   параллельно идут compaction, `DROP`, `TRUNCATE` или retention.
2. Move-операция не должна перемещать папку под активным читателем.
3. Если операция не может безопасно выполниться при активном читателе,
   она получает явную ошибку, а не ломает читающий запрос.
4. Lease — runtime-состояние, не durable metadata. После рестарта сервера
   старых читателей нет.
5. Внешние/S3-таблицы не пиннятся: MDTPDB не удаляет их данные.
6. View пиннит базовые управляемые таблицы и выбранные партиции, а не сам
   view.

## 3. Lifecycle читателя

Текущая цепочка:

```text
child: resolve metadata -> rewrite SQL -> execute/read parquet -> stream batches
parent: exec_sql -> get_schema_and_generator -> pending ticket -> do_get
child: end_query / child stop
```

Lease должен быть получен **до** первого чтения parquet и освобождён после
завершения чтения. Нужно учесть:

- нормальное завершение generator;
- ошибку выполнения;
- cancel;
- закрытие/отключение сессии;
- падение child-процесса;
- `get_flight_info()` без последующего `do_get()` (pending ticket);
- долгий запрос, который не должен терять lease из-за короткого TTL.

## 4. Варианты размещения lease registry

### A. Parent-owned registry

`ReaderLeaseManager` живёт в parent рядом с `CatalogService` и
`CompactionWorker`.

Плюсы:

- проверка lease и изменение каталога могут идти под одним `CatalogLock`;
- нет RPC на каждый GC;
- metadata service остаётся сервисом snapshot'ов;
- проще тестировать состояние и жизненный цикл.

Минусы:

- нужен handshake между session child и parent: child должен передать
  зависимости и snapshot version, а parent — выдать lease token до execute.

### B. Registry в metadata service

Session child уже общается с metadata service, поэтому запрос lease можно
добавить в этот RPC.

Плюсы:

- проще child-сторона;
- metadata service уже знает snapshot version.

Минусы:

- runtime lease состояние смешивается с snapshot-сервисом;
- parent-операции (catalog/compaction) должны ходить в metadata service при
  проверке lease;
- появляется дополнительная связность между control-plane процессами.

**Предварительная рекомендация:** вариант A, parent-owned registry. Вариант B
оставить как возможное упрощение, если handshake с session child окажется
слишком инвазивным.

## 5. Предлагаемая модель (вариант A)

### 5.1 Lease

```text
token
session_id
query_id
snapshot_version
dependencies:
    (table_id, partition_id)   # partition_id=None для непартиционной таблицы
created_at
expires_at / heartbeat
```

Lease — in-memory запись в parent. Он не попадает в `metadata_db` и не
переживает рестарт сервера.

### 5.2 Dependency log в rewrite

В `rewrite_sql()`/`TableResolver` добавить optional `dependency_log`,
аналогично существующему `partition_log`.

При разрешении управляемой таблицы записывать:

- `table_id`;
- выбранные `partition_id` для партиционной таблицы;
- `(table_id, None)` для непартиционной.

View рекурсивно добавляет зависимости базовых таблиц. Temp-таблицы не
пиннятся. External/S3 пропускаются.

Это точнее, чем разбирать готовый SQL: rewrite уже делает partition pruning и
знает разворачивание view.

### 5.3 Acquire до execute

1. Child получает metadata snapshot вместе с `version`.
2. Child делает rewrite и получает `dependency_log`.
3. Child отправляет parent `lease_request(version, dependencies)`.
4. Parent под `CatalogLock` проверяет:
   - metadata version всё ещё равна version запроса;
   - зависимости существуют.
5. Parent регистрирует lease и возвращает token.
6. Child выполняет SQL.
7. Parent освобождает lease по завершении/cancel/ошибке/закрытии сессии.

### 5.4 Гонка resolve → acquire

Без проверки version возможна ситуация:

```text
query resolved snapshot V
DDL committed snapshot V+1 and deleted files
query acquires lease for V
query fails with missing parquet
```

Поэтому `lease_request` должен проверять version под `CatalogLock`. Если
version изменилась, child перечитывает metadata/rewrite или получает явную
ошибку. Если же lease уже существует до DDL, DDL обязан его увидеть и
отказаться/отложить операцию.

### 5.5 Гранулярность

Первый вариант — table/partition level, не file-level:

- непартиционная таблица: `(table_id, None)`;
- партиционная: выбранные `(table_id, partition_id)`;
- DDL на всю таблицу проверяет любой lease этой таблицы.

File-level pinning точнее, но требует хранить наборы файлов, generations и
deferred GC. Для первого внедрения это лишняя сложность.

## 6. Поведение операций при активном lease

### Compaction

Compaction может продолжать merge и manifest swap. Удаление старых файлов для
пиннутой таблицы/партиции пропускается. После освобождения lease следующий
проход GC доберёт файлы.

### DROP / TRUNCATE / DROP PARTITION / retention

Вариант для первого внедрения — **fail fast**:

```text
55P03: object is being read; cancel the query or retry later
```

Проверка выполняется до изменения каталога. Если читателей нет — обычный
commit и удаление.

Более дружелюбный, но сложный вариант — commit metadata и отложить удаление
файлов до окончания lease. Для этого нужен durable/in-memory garbage queue и
startup cleanup. Это отдельный следующий этап.

### ALTER SET SCHEMA / DETACH TABLE / DETACH PARTITION

Откладывать нельзя: старый snapshot указывает на старый path, а rename его
уберёт. При активном lease операция получает `55P03`; при отсутствии
читателей выполняется существующий move journal.

`catalog_move` продолжает отвечать за crash consistency, reader lease — за
активных читателей.

### External/S3

Не пиннятся: MDTPDB не удаляет данные внешних таблиц.

## 7. TTL и зависшие lease

Нужно предусмотреть:

- `get_flight_info()` может выполнить query, но клиент может не вызвать
  `do_get()` — generator/ticket остаётся pending;
- client может оборвать поток;
- child может упасть;
- долгий запрос не должен терять lease из-за короткого TTL.

Предложение:

- основной механизм — явный release по `end_query`/cancel/close;
- parent хранит lease до закрытия worker'а;
- дополнительный safety TTL и periodic cleanup для потерянных/pending ticket'ов;
- для долгих активных запросов — heartbeat или отсутствие короткого TTL,
  пока worker жив.

## 8. Предварительный план изменений

1. `sql/rewrite.py` — optional `dependency_log` и тесты на tables/views/partitions.
2. Новый `ReaderLeaseManager` в parent-слое.
3. `SQLSessionWorker` / metadata service client:
   - возвращать `version` из `resolve`;
   - lease request/grant до execute;
   - release в generator/cancel/close.
4. `CatalogService`/lifecycle/partitions — проверка lease перед destructive и
   move операциями.
5. `CompactionWorker._gc` — пропускать закреплённые файлы.
6. Startup/close — очистка leases при завершении сессий.
7. Тесты:
   - долгий SELECT + DROP/TRUNCATE/compaction;
   - SELECT + ALTER SET SCHEMA/DETACH;
   - cancel/close reader → GC проходит;
   - version race → retry/error;
   - view и partitioned dependencies.

## 9. Открытые вопросы

1. При активном читателе DDL — fail fast (`55P03`) или ждать с timeout?
2. Оставляем ли lease только на SELECT/CTAS/export, или permanent DML тоже
   должен брать reader lease?
3. Нужен ли deferred GC для DROP/TRUNCATE сразу, или сначала fail-fast?
4. Safety TTL: какой? Или достаточно release по worker close + очистки
   pending ticket'ов?
5. Вариант A (parent-owned registry) или вариант B (registry в metadata
   service)?

## 10. Связанные документы

- [Storage Compatibility Contract и durability-контракт операций](storage-compatibility-contract.md)
- [Vision: управление ресурсами и защита от пользовательской нагрузки](resource-governance-vision.md)
- [Принципы рефакторинга](refactoring.md)
