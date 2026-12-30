# Arrow Flight SQL

Поведение типов для новых типов: [Flight SQL JDBC](clients/flight-sql-jdbc.md).

MDTPDB предоставляет стандартный слой Arrow Flight SQL на том же Flight
listener, что и существующий собственный Arrow Flight API. Стандартные
protobuf-сообщения Flight SQL помещаются в `FlightDescriptor.command` и Flight
actions; прежние raw SQL и JSON actions продолжают работать.

Flight SQL выбран предпочтительным SQL-интерфейсом для колоночных и
Arrow-нативных нагрузок: он проектировался специально для колоночных баз и
передаёт результаты в виде Arrow-батчей. PostgreSQL wire остаётся путём
совместимости с существующими PostgreSQL-инструментами.

## Аутентификация

Действия `login` и заголовки `session-id` / `session-token` остаются
доступными.

Поддерживается стандартная header-based аутентификация:

- обычный MDTPDB session token можно передать как
  `Authorization: Bearer <session_id>:<session_token>`;
- стандартные Flight SQL-клиенты могут выполнить handshake
  `authenticate_basic_token` с пользователем и паролем; сервер создаёт сессию
  и возвращает bearer token в заголовках ответа.

Сессия, созданная Basic handshake, использует настроенную базу по умолчанию.
Стандартные session actions `SetSessionOptions`, `GetSessionOptions` и
`CloseSession` поддерживаются; опции `catalog` и `schema` меняют контекст
запросов сессии. SQL `USE <database>` (и `USE DATABASE <database>`)
переключает текущую базу в существующей сессии как update-команда, например
через JDBC `Statement.executeUpdate("USE analytics")`.

JDBC-клиенты могут выбрать стартовую базу параметром подключения `catalog`,
например
`jdbc:arrow-flight-sql://HOST:PORT/?useEncryption=false&catalog=mydb`.
Используется именно `catalog`, а не `database`: Arrow Flight SQL JDBC driver
передаёт неизвестные параметры URL как gRPC-заголовки. В DBeaver это можно
задать в URL подключения или как driver property; после изменения нужно
переподключиться.

## Поддерживаемые команды

Метаданные (`GetFlightInfo` / `GetSchema` / `DoGet`):

- `CommandGetCatalogs`;
- `CommandGetDbSchemas`;
- `CommandGetTables`, включая `include_schema`;
- `CommandGetTableTypes`;
- `CommandGetSqlInfo`;
- `CommandGetPrimaryKeys`, `CommandGetExportedKeys`,
  `CommandGetImportedKeys`, `CommandGetCrossReference`;
- `CommandGetXdbcTypeInfo`.

Команды ключей и XDBC-типов сейчас возвращают стандартные пустые схемы:
в MDTPDB нет первичных/внешних ключей и отдельного XDBC type metadata.

Запросы и изменения:

- `CommandStatementQuery` через `GetFlightInfo` + `DoGet`;
- `CommandStatementUpdate` через `DoPut` для catalog DDL, DML и CTAS;
- `CommandStatementIngest` через `DoPut` для Arrow bulk ingest;
- `CommandPreparedStatementQuery` и `CommandPreparedStatementUpdate`;
- actions `CreatePreparedStatement` и `ClosePreparedStatement`;
- actions `SetSessionOptions`, `GetSessionOptions`, `CloseSession`;
- `CancelFlightInfo` для выполняющихся запросов;
- `GetSchema` для запросов и prepared statements.

Prepared statements поддерживают bind-параметры через `DoPut`-батчи
`CommandPreparedStatementQuery` / `CommandPreparedStatementUpdate`. Запрос
выполняется с одним набором параметров; update принимает несколько наборов и
выполняет их по очереди. Транзакции и savepoints не заявлены и отклоняются.

`mdp.*` system views доступны через `CommandStatementQuery` (и прежний raw
query path). Они направляются в coordinator system-query engine вместо session
worker; discovery и остальные административные API описаны в
[Типизированный MDTP Flight API](flight-api.md).

Простые MDTP SQL info-вызовы также работают через Flight SQL, например
`SELECT mdp_version()`, `SELECT mdp_duckdb_version()`, `SELECT mdp_current_user()`,
`SELECT mdp_session_id()`,
`SELECT mdp_catalog_version()`, `SELECT mdp_is_superuser()` и
`SELECT mdp_uptime_seconds()`. Простые списки таких вызовов можно объединять
в одном SELECT, например
`SELECT mdp_version() AS version, mdp_current_user() AS who`. Они используют
тот же протокольно-нейтральный evaluator, что и PostgreSQL frontend.

Административный SQL доступен и DBeaver/Flight SQL-клиентам:

```sql
CREATE USER analyst WITH PASSWORD 'Password1!';
ALTER USER analyst WITH PASSWORD 'Password2!';
CREATE ROLE readers;
GRANT readers TO analyst;
REVOKE readers FROM analyst;
DROP ROLE readers;
DROP USER analyst;

SELECT * FROM mdp.users;
SELECT * FROM mdp.settings;
SELECT * FROM mdp.compatibility;
SELECT * FROM mdp.server_info;
SELECT * FROM mdp.replication_status;
SELECT * FROM mdp.system_views;
SELECT * FROM mdp.roles;

SELECT * FROM mdp_backup_metadata('/backup/catalog.duckdb');
SELECT * FROM mdp_import_duckdb('/import/source.duckdb', 'imported');
SELECT * FROM mdp_dml_wal_reset('RESET');
SELECT * FROM mdp_compact('main', 'public', 'events', true);
SELECT * FROM mdp_cancel('<session_id>');
SELECT * FROM mdp_cancel_dml('<operation_id>');
SELECT * FROM mdp_kill('<session_id>');
```

SQL-поверхность и typed Flight API вызывают одни и те же серверные и
каталожные операции.

Сессионные временные таблицы работают и через стандартные Flight SQL updates:

```sql
CREATE TEMP TABLE temp_orders AS
SELECT * FROM public.orders WHERE created_at >= current_date;
INSERT INTO temp_orders VALUES (...);
SELECT count(*) FROM temp_orders;
DROP TABLE temp_orders;
```

`CommandGetDbSchemas` и `CommandGetTables` отдают глобальную schema `mdp` и её
system views под каждым каталогом, поэтому они видны в дереве объектов
DBeaver. Имена с каталогом вроде `main.mdp.sessions` поддерживаются.

## Arrow-таблицы

Все metadata, результаты запросов и ingest-потоки используют Arrow. Результаты
DDL/DML возвращаются через стандартный `DoPutUpdateResult`; metadata-команды
Flight SQL возвращают стандартные Arrow-схемы.

Стандартный Python ADBC Flight SQL driver 1.13.0 проверен на подключении,
metadata discovery, ad-hoc запросах, параметризованных prepared queries,
параметризованных update и `executemany` update.

## Граница совместимости

Собственный Arrow Flight API MDTPDB и Flight SQL API разделяют один listener;
маршрут выбирается по command/ticket/action. Существующий raw SQL (`SELECT` в
`FlightDescriptor.command`) и собственные JSON actions не изменены.
