# Arrow Flight SQL

MDTPDB предоставляет стандартный слой Arrow Flight SQL на том же Flight
listener, что и существующий собственный Arrow Flight API. Стандартные
protobuf-сообщения Flight SQL помещаются в `FlightDescriptor.command` и Flight
actions; прежние raw SQL и JSON actions продолжают работать.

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
запросов сессии.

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
- `GetSchema` для запросов и prepared statements.

Prepared statements выполняют SQL без bind-параметров. Привязка параметров
пока не реализована; транзакции и savepoints не заявлены и отклоняются.

## Arrow-таблицы

Все metadata, результаты запросов и ingest-потоки используют Arrow. Результаты
DDL/DML возвращаются через стандартный `DoPutUpdateResult`; metadata-команды
Flight SQL возвращают стандартные Arrow-схемы.

## Граница совместимости

Собственный Arrow Flight API MDTPDB и Flight SQL API разделяют один listener;
маршрут выбирается по command/ticket/action. Существующий raw SQL (`SELECT` в
`FlightDescriptor.command`) и собственные JSON actions не изменены.
