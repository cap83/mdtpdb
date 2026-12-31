# Разработчикам: путь выполнения операций

> Внутренняя заметка для разработчика; не включена в публичное оглавление.

**English version:** [operations.md](../../dev/operations.md).

Документ описывает, какие классы участвуют в основных операциях
ModiTopDB и какой путь проходит команда — от входа в протокол до результата
или побочного действия. Это карта текущего кода, а не отдельная
спецификация поведения; при расхождении источником истины является код и
тесты.

## 1. Компоненты и владение

| Компонент | Где | Ответственность |
|---|---|---|
| Координатор | `src/mdtpdb/server/server.py::MdtpServer`, mixins в `server/components/` | Собирает процесс, держит дочерние сервисы, сессии, метрики, публикацию metadata, DML/ingest/compaction-адаптеры. |
| Catalog service | `catalog/rpc/service_process.py::CatalogServiceProcess`, `catalog/operations/service.py::CatalogService` | Единственный владелец DuckDB-каталога и его изменений; коммитит metadata, публикует change log. |
| Metadata service | `metadata_service/service.py::MetadataService`, `metadata_service/read_model.py::MetadataReadModel` | Хранит snapshot для чтения сессиями и отдаёт узкий query metadata slice. |
| PostgreSQL gateway | `protocols/postgres/gateway.py::PgGatewayProcess`, `protocols/postgres/connection.py::MdtpPostgresConnection` | `riffq` + PostgreSQL protocol; разбирает SQL и вызывает общий dispatcher. |
| Flight gateway | `protocols/flight/flight_gateway.py::FlightGatewayProcess`, `protocols/flight/flight_server.py::FlightServer` | Транспорт Arrow Flight / Flight SQL / typed API. |
| Flight session service | `protocols/flight/flight_session_service.py::FlightSessionService` | Сессии, query tickets, reader lease, ingestion streams, admin actions. |
| Session worker | `session/sql_session_worker.py::SQLSessionWorker` | Долгоживущий worker с DuckDB connection: SELECT, rewrite, временные таблицы, результат. |
| SQL dispatcher | `sql/dispatcher.py::SqlCommandDispatcher` | Общий слой каталога, CTAS и DML для PG/Flight SQL. |
| Catalog mirror/client | `catalog/metadata/mirror.py::CatalogMirror`, `catalog/api/client.py::CatalogClient` | Локальная копия snapshot и RPC-фасад над catalog service. |
| DML scheduler | `dml/scheduler/write_service.py::DmlWriteScheduler`, `dml/scheduler/queue.py::DmlQueue`/`DmlWal` | Очередь и WAL постоянного DML; запускается внутри catalog service. |
| DML executor/workers | `dml/workers/executor.py::DmlExecutor`, `dml/workers/insert_worker_pool.py::DmlWorkerPool` | Исполняет DML-файлы через worker-процессы и коммитит manifest. |
| Ingestion workers | `storage/ingestion/ingest_worker_pool.py::IngestionWorkerPool` | Пишет Arrow-батчи в Parquet для Flight ingest. |
| Compaction | `storage/compaction/service.py::CompactionServiceProcess`, `worker.py` | Фоновое слияние файлов, проверка reader lease и GC. |

Процессная схема и инварианты подробнее описаны в
[`doc/ru/arch.md`](../arch.md) и ADR в `doc/ru/adr/`.

## 2. Точки входа

### PostgreSQL

`MdtpPostgresConnection.handle_query` (`protocols/postgres/handlers/connection_lifecycle.py`)
передаёт SQL в `sql_frontend.handle_pg_query` через `QueryCommandMixin`.
`handle_pg_query` классифицирует команду и выбирает один из путей:

1. системные/служебные вызовы (`mdp_*`, info, type/view introspection);
2. `parse_command` → catalog DDL → `_handle_catalog`;
3. `parse_create_table_as` → CTAS;
4. `submit_dml` → постоянный DML;
5. всё остальное — `connection._reader(sql)`:
   PostgreSQL-сессия открывает Flight-сессию (`MdtpFlightClient`), получает
   `query_reader`, а rust/riffq-runtime передаёт строки клиенту.

Таким образом, **PostgreSQL не исполняет SELECT своей отдельной реализацией**:
он использует тот же Flight session path, что и Arrow Flight, добавляя
PG-specific классификацию, типы и транспорт.

### Arrow Flight SQL

`FlightServer.get_flight_info` / `do_get` / `do_put` разбирают Flight SQL
`Any`-команды и вызывают `FlightSqlService` или `FlightSessionService`.
Query идёт в тот же `SQLSessionWorker`; результат возвращается через
result slots и Arrow-батчи.

### Typed Flight API

`FlightServer.do_action`/`get_flight_info` передаёт typed-команды в
`MdtpFlightService` (`protocols/mdtp_flight/service.py`). Read-команды
возвращают Arrow-таблицы, mutation-команды — `CommandResult`. Это основной
API для административных действий и `ansodp`-интеграции, включая node API.

Публичные action-типы перечислены в `FlightServer.list_actions`:
`login`, `logout`, `health`, `create_user`, `compact`, `backup_metadata`,
`cancel`, `kill`, а также стандартные Flight SQL actions
(`CreatePreparedStatement`, `ClosePreparedStatement`, `SetSessionOptions`,
`GetSessionOptions`, `CloseSession`, `CancelFlightInfo`) и
`mdtpdb.flight.Command` для typed-команд. Read/action-команды самого typed
API перечислены в `protocols/mdtp_flight/protocol.py`
(`READ_COMMANDS`, `ACTION_COMMANDS`, `IMPORT_COMMANDS`).

## 3. Матрица операций

| Операция | Вход | Основные классы/методы | Результат или действие |
|---|---|---|---|
| Вход/аутентификация, создание сессии | PG `handle_connect`/`handle_auth`; Flight action `login`/Basic auth | `MdtpPostgresConnection`, `ConnectionLifecycleMixin`, `FlightSessionService.login`, `CatalogIdentityService.authenticate` | `MdtpPostgresConnection` получает `user/password`; Flight возвращает `session_id`/`session_token`, создаёт `SQLSessionWorker`. |
| SELECT/EXPLAIN/DESCRIBE/SHOW | PG query, Flight SQL query, Flight session | `handle_pg_query`, `FlightSessionService.query_start`, `SQLSessionWorker.exec_sql`, `MetadataServiceClient.resolve`, `build_query_metadata`, `rewrite_sql` | Батчи результата через PG/Flight; reader lease держится до закрытия ticket. |
| Каталог DDL | SQL `CREATE/ALTER/DROP/GRANT/...` (PG или Flight SQL update) | `parse_command`, `SqlCommandDispatcher.execute_catalog_command`, `CatalogService.execute`, `CatalogDDLService`/`CatalogLifecycleService`/`CatalogEnumTypeService`/`CatalogPermissionsService`/`CatalogPartitionService` | `_persist()`: DuckDB commit, change log, publish metadata; результат — пустой/табличный ответ. |
| CTAS | SQL `CREATE TABLE ... AS SELECT` | `SqlCommandDispatcher.execute_create_table_as`, `CatalogWriteService.begin_promotion`/`finish_promotion`, `export_session_parquet` | Session worker пишет Parquet; catalog регистрирует файл и коммитит manifest. |
| Постоянный DML | SQL `INSERT/UPDATE/DELETE/REORDER` | `SqlCommandDispatcher.submit_dml`, `ServerDmlMixin.submit_dml`, `DmlQueue.submit`, `DmlWriteScheduler`, `DmlExecutor`, `DmlWorkerPool`, `CatalogWriteService` | Job в `dml.wal`; scheduler выполняет через worker; manifest коммитится в catalog; PG/Flight возвращает job/row count (с `WAIT` — ожидание). |
| Временные таблицы/DDL/DML | SQL с `TEMP`/temp-таблицей | `_temp_table_ddl`, `SQLSessionWorker`, `SqlSessionRequired` | Изменения только в session DuckDB; catalog не затрагивается. |
| Flight ingest | Arrow `do_put` (JSON/typed/Flight SQL ingest) | `FlightServer.do_put`, `FlightSessionService.ingest_*`, `ServerDmlMixin.prepare_ingest_stream`/`finish_ingest_stream`, `IngestionWorkerPool`, `CatalogWriteService.prepare_ingest`/`commit_ingest` | Worker пишет Parquet, catalog атомарно добавляет файл в manifest; результат — rows/bytes/schema. |
| Административные SQL/actions | `mdp_backup_metadata`, `mdp_import_duckdb`, `mdp_dml_wal_reset`, `mdp_compact`, `mdp_cancel`, `mdp_kill`, `mdp_set_setting`/`mdp_get_setting`, typed actions | `AdminSqlExecutor`, `ServerObservabilityMixin`, `ServerDmlMixin`, `CatalogTransferService`, typed `MdtpFlightService._*` | Метаданные/состояние/очередь/подписки/новый каталог; ничего другого, кроме указанного действия. |
| Пользователи, роли, права | `CREATE/ALTER/DROP USER`, `CREATE/DROP ROLE`, `GRANT/REVOKE`, `ALTER DEFAULT PRIVILEGES`, `GRANT ... ON ...` | `handle_pg_query` (user/role), `AdminSqlExecutor`, `CatalogService`/`CatalogIdentityService`/`CatalogPermissionsService`, typed `MdtpFlightService._create_user`/`_grant_role`/`_alter_default_privileges` | Commit metadata + publish snapshot; права становятся видны новым resolve. |
| Backup manifest / metadata | `mdp.backup_manifest`; `mdp_backup_metadata`; typed `BackupMetadataRequest` | `ServerObservabilityMixin.backup_manifest`, `storage/backup.py::build_backup_manifest`, `CatalogTransferService.backup_metadata` | Manifest — read-only список файлов; backup metadata — standalone DuckDB-файл каталога (без Parquet). |
| Node table-file API | `NodeListTableFilesRequest`, `NodeGetTableStatsRequest`, `NodeExportTableFileRequest`, `NodeImportTableFileRequest` | `MdtpFlightService._node_*`, `runtime/node_parts.py`, ingest path для import | Список/статистика/экспорт файла или новый Parquet-файл в таблице. |
| Фоновая compaction | таймер/`mdp_compact` | `CompactionServiceProcess`, `storage/compaction/worker.py`, `CatalogWriteService.apply_compaction` | Новый merged Parquet-файл и замена manifest; старые файлы удаляются с учётом reader lease/grace. |

## 4. Общий путь SELECT

1. PG: `handle_query` → `_run_query` → `handle_pg_query` → `_query_reader`.
   Flight: `FlightServer.get_flight_info`/`do_get` → `FlightSessionService.query_start`.
2. `FlightSessionService` валидирует `session_id`/`session_token` через
   `SessionManager.validate`, выбирает `SQLSessionWorker`.
3. Для обычного SELECT создаётся `_ReaderLease`; он вызывает
   `CatalogService.acquire_reader_lease`, фиксируя `catalog_snapshot`.
4. `SQLSessionWorker` вызывает `MetadataServiceClient.resolve` → сервер
   строит `QueryMetadata` (`build_query_metadata`, `metadata_service/query_index.py`).
5. `rewrite_sql` проверяет права/таблицы, подставляет Parquet-источники и
   возвращает DuckDB SQL.
6. Worker исполняет SQL в DuckDB, складывает батчи в result slots.
7. `query_next`/`query_release` (Flight) или PG stream получают батчи;
   при завершении `_QueryTicket`/`_ReaderLease` освобождают admission и lease.
8. Ошибки/паузы: `cancel`, `CancelFlightInfo` и закрытие reader'а завершают
   ticket и освобождают ресурсы.

Важно: `metadata` и `SQLSessionWorker` живут в разных процессах.
`MetadataService` не владеет DuckDB-каталогом; он получает snapshots от
catalog service через `CatalogMirror`/`publish_metadata`.

## 5. DDL и каталог

Общий путь для PG/Flight SQL:

```text
parse_command
  -> SqlCommandDispatcher.execute_catalog_command
  -> CatalogClient.execute (encode/decode command)
  -> CatalogService.execute
  -> operation service (DDL / lifecycle / enum / permissions / partitions)
  -> CatalogService._persist
  -> DuckDBMetadataRepository.save_changes
  -> CatalogService.publish
  -> MetadataService (incremental change set или full snapshot)
```

Классы операций:

| Команды | Сервис |
|---|---|
| `CreateDatabase`, `CreateSchema`, `CreateTable`, `RegisterTable`, `CreateView`, `AlterObjectSchema`, `AlterObjectRename` | `CatalogDDLService` (`catalog/operations/ddl.py`) |
| `Drop`, `TruncateTable`, `DetachTable`, drop database/schema | `CatalogLifecycleService` (`lifecycle.py`) |
| `CreateEnumType`, `DropEnumType`, `AlterEnumTypeAddValue` | `CatalogEnumTypeService` (`enums.py`) |
| `PartitionTable`, `AlterPartition`, `AlterPartitionPolicy` | `CatalogPartitionService` (`partitions.py`) |
| `Grant`, `AlterDefaultPrivileges`, `AlterOwner`, `ReassignOwned` | `CatalogPermissionsService` (`permissions.py`) + user/role helpers |
| `ShowDatabases`, `ShowSchemas`, `ShowTables` | методы `CatalogService._show_*` |
| `mdp_get_ddl`/`mdp_script_ddl` | `CatalogScriptingService` (`scripting.py`) |
| metadata backup / DuckDB import | `CatalogTransferService` (`transfer.py`) |
| CTAS/ingest/compaction commits | `CatalogWriteService` (`writes.py`) |

`CatalogService._persist()` всегда идёт через `_commit_changes()` и `publish()`.
DML workers и ingestion workers не меняют каталог напрямую: они передают
подготовленные `state`/файлы в catalog service, а manifest commit делает
catalog service.

## 6. DML

Постоянный DML (не временные таблицы) не исполняется в session worker:

1. `SqlCommandDispatcher.submit_dml` → `ServerDmlMixin.submit_dml` → `parse_dml`
   проверяет SQL, права, таблицу и получает `DmlSpec`.
2. `DmlQueueClient` отправляет job в `DmlWriteScheduler` (catalog service).
3. `DmlQueue.submit` сначала пишет enqueue-запись в `DmlWal`, затем job
   попадает в in-memory queue.
4. Scheduler запускает worker таблицы и вызывает `DmlExecutor` через
   coordinator RPC.
5. `DmlExecutor` для INSERT/UPDATE/DELETE выбирает path:
   - prefetch/prepare через `CatalogService.prepare_ingest`;
   - файл пишет `InsertWorkerProcess` (или partitioned staging);
   - `CatalogService.commit_ingest`/`apply_compaction` заменяет manifest.
6. `DmlQueue` фиксирует результат в WAL/состоянии; PG/Flight получает job
   (`status`, `operation_id`, `rows_affected`) или ждёт при `WAIT`.
7. При рестарте `DmlWriteScheduler.start` вызывает `DmlQueue.recover` и
   повторно разбирает queued job'ы.

Параллельность: разные таблицы могут исполняться параллельно; для одной
таблицы scheduler держит очередность. `DmlWorkerPool` ограничивает число
worker-процессов; лимиты памяти/потоков задаются конфигурацией.

## 7. Временные объекты и CTAS

- `CREATE TEMP TABLE`, временные DML и изменения в session DuckDB выполняет
  `SQLSessionWorker`; `SqlCommandDispatcher` при необходимости поднимает
  `SqlSessionRequired`, и PG/Flight отправляет SQL в session path.
- CTAS — отдельный двухфазный путь: catalog создаёт target/metadata
  (`begin_promotion`), session worker пишет Parquet, затем catalog
  регистрирует файл (`finish_promotion`). Идемпотентность обеспечивается
  `request_id`/`claim_request`.

## 8. Ingestion и Flight SQL

- `FlightServer.do_put` разбирает JSON/typed/Flight SQL ingest. Для каждого
  stream `FlightSessionService` готовит `state` (target, schema, mode,
  operation id), worker пишет батчи, затем `finish_ingest` передаёт результат
  в `ServerDmlMixin`/`CatalogWriteService` для manifest commit.
- Flight SQL `CommandStatementUpdate` идёт в
  `FlightSqlService.statement_update` → `SqlCommandDispatcher.execute_update`
  → catalog/CTAS/DML. Prepared statements хранят SQL и bind-параметры в
  `FlightSqlService`; `do_put` с `CommandPreparedStatementQuery` связывает
  таблицу и выполняет update/query.
- Arrow Flight typed mutations (`MdtpFlightService.action`) — это отдельный
  control API; он не проходит через SQL dispatcher. Read-команды возвращают
  Arrow-таблицы, mutation-команды возвращают `CommandResult`.

## 9. Backup и административные действия

- `mdp.backup_manifest` вызывает `ServerObservabilityMixin.backup_manifest`
  → `build_backup_manifest`. Это только чтение; в файлы ничего не копируется.
- `mdp_backup_metadata` (PG/SQL) и `BackupMetadataRequest` (typed Flight)
  вызывают `ServerObservabilityMixin.backup_metadata` →
  `CatalogClient.backup_metadata` → `CatalogTransferService.backup_metadata`.
  Последний под `catalog._lock` делает DuckDB `COPY FROM DATABASE` в отдельный
  файл и fsync; Parquet-данные не копируются.
- `mdp_import_duckdb` идёт через `AdminSqlExecutor` →
  `CatalogTransferService.import_duckdb`: читает исходный DuckDB-файл,
  экспортирует таблицы в Parquet и регистрирует их в каталоге.
- `mdp_dml_wal_reset` → `ServerDmlMixin.reset_dml_wal` → `DmlQueue.reset_wal`
  (суперадмин; queue/WAL архивируется, queued jobs отменяются).
- `mdp_compact` → `ServerDmlMixin.compact` → compaction service.
- `mdp_cancel`/`mdp_kill` → `ServerSessionMixin`/session manager; активный
  worker получает cancel, ticket/reader освобождается.
- `mdp_set_setting`/`mdp_get_setting` → `AdminSqlExecutor` → session/resource
  state; `SetSessionResourcesRequest` — typed Flight аналог изменения
  ресурсов.

## 10. Где смотреть при отладке

- PG frontend и классификация SQL: `protocols/postgres/sql_frontend.py`.
- Сессия и результат: `protocols/flight/flight_session_service.py`,
  `session/sql_session_worker.py`.
- Metadata slice: `metadata_service/subset.py`,
  `metadata_service/query_index.py`.
- Catalog commit/publish: `catalog/operations/service.py`,
  `server/components/metadata.py`.
- DML: `dml/scheduler/queue.py`, `dml/workers/executor.py`,
  `dml/workers/insert_worker.py`, `catalog/operations/writes.py`.
- Файлы и manifest: `storage/files/store.py`, `storage/backup.py`,
  `storage/compaction/worker.py`.
- Публичный протокол: `protocols/mdtp_flight/protocol.py`,
  `protocols/flight_sql/protocol.py`, `protocols/flight/flight_server.py`.
