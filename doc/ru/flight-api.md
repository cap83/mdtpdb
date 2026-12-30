# Типизированный MDTP Flight API

Типизированный MDTP Flight API — Arrow-нативный API управления и мониторинга
на том же Flight listener, что Flight SQL и прежний custom Flight API. Он
использует protobuf-пакет `mdtpdb.flight` и типизированные запросы вместо
JSON-body в actions.

У typed API есть независимая мажорная версия. Текущий контракт — **v1**
(protobuf-пакет `mdtpdb.flight`): `GetServerInfo` возвращает
`api_version = "v1"`, `api_major = 1` и
`supported_api_versions = ["v1"]`, а `server_version` остаётся версией сервера
MDTPDB. Контракт v1 остаётся beta до 1.0 и может меняться до этого момента;
после 1.0 несовместимые изменения требуют новой мажорной версии API.
Capability-флаги остаются механизмом discovery для аддитивных возможностей.
Окно поддержки старой мажорной версии определяется для каждого breaking
change и объявляется через `supported_api_versions`.

## Транспорт

- **Read-команды** упаковываются в `FlightDescriptor.command` как
  `google.protobuf.Any` и читаются через `GetFlightInfo` / `GetSchema` /
  `DoGet`. Результат — Arrow-таблицы.
- **Mutations** используют Flight action `mdtpdb.flight.Command`. Body —
  `Any(Request)`, результат — `Any(CommandResult)`.
- Аутентификация, session headers и Basic/Bearer-токены такие же, как у
  остального Flight endpoint.
- Исходный protobuf — `proto/MdtpFlight.proto`; Python-модуль —
  `mdtpdb.protocols.mdtp_flight.MdtpFlight_pb2`.

`CommandResult` содержит сообщение, число затронутых объектов и
необязательное `detail`. Например, `SetSessionResources` возвращает
`SetSessionResourcesResult` в `detail`.

## Read-команды

| Request | Arrow-результат |
|---|---|
| `GetServerInfoRequest` | `product_name`, `server_version`, `duckdb_version`, `api_version`, `wire_protocol`, `capabilities`, `flight_sql`, `system_views`, `transactions_supported`, `substrait_supported`, `active_sessions`, `catalog_snapshot`, `mode`, `read_only`, `api_major`, `supported_api_versions` |
| `ListSystemViewsRequest` | `name`, `description`, `example_sql` |
| `ListUsersRequest` | `name`, `oid`, `superuser`, `must_change_password`, `password_set` |
| `GetUserRequest` | те же колонки, одна строка |
| `ListRolesRequest` | `role_name`, `member_name` |
| `GetRoleRequest` | те же колонки, отфильтровано по роли |
| `GetSettingsRequest` | `name`, `value`, `category`, `mutable`, `restart_required`, `source`; необязательный `prefix` |
| `GetSessionResourcesRequest` | `memory_limit_bytes`, `threads`, `resource_mode`, `requested_memory_bytes`, `requested_threads` |
| `GetCompatibilityInfoRequest` | `feature`, `pg_syntax`, `flight_api`, `status`, `notes` |

`GetSettings` только для чтения и отдаёт curated allowlist несекретных
настроек. Runtime-изменение серверных настроек через этот API не
поддерживается; ресурсы сессии меняются через `SetSessionResources` или SQL
`SET mdp_*`.

`ListUsers`, `ListRoles` и `GetSettings` требуют superuser, если пользователи
настроены. `GetUser` также разрешает пользователю прочитать себя.

## Мутирующие команды

| Request | `detail` результата |
|---|---|
| `SetSessionResourcesRequest` | `SetSessionResourcesResult` |
| `CreateUserRequest` | — |
| `DropUserRequest` | — |
| `SetPasswordRequest` | — |
| `CreateRoleRequest` | — |
| `DropRoleRequest` | — |
| `GrantRoleRequest` | — |
| `RevokeRoleRequest` | — |
| `AlterDefaultPrivilegesRequest` | — |
| `BackupMetadataRequest` | `BackupMetadataResult` |
| `ImportDuckDBRequest` | `ImportDuckDBResult` |
| `ResetDmlWalRequest` | `ResetDmlWalResult` |
| `CancelQueryRequest` | — |
| `KillSessionRequest` | — |
| `CompactRequest` | — |

Права администратора по-прежнему проверяются в серверных/каталожных сервисах.
Пароли пользователей write-only и никогда не возвращаются read-командами.
Объектные привилегии по-прежнему можно выдавать через стандартный Flight SQL
`CommandStatementUpdate`.

### Session resources

`SetSessionResources` и `GetSessionResources` — симметричные команды текущей
сессии. Обе отдают effective и requested значения:

```proto
message SessionResources {
  int64 memory_limit_bytes = 1;
  int32 threads = 2;
  string resource_mode = 3;
  int64 requested_memory_bytes = 4;
  int32 requested_threads = 5;
}
```

`SetSessionResourcesRequest` принимает optional memory/threads и флаги
`reset_memory` / `reset_threads`. То же доступно через Flight SQL:

```sql
SET mdp_memory_limit = '4GB';
SET mdp_threads = 4;
```

## System views

Все `mdp.*` system views доступны через стандартный Flight SQL и через
прежний raw Flight query:

```sql
SELECT * FROM mdp.sessions;
SELECT * FROM mdp.active_queries;
SELECT * FROM mdp.dml_queue;
```

Gateway направляет запрос, определённый как system query, в coordinator's
system-query engine вместо session worker. `GetSchema` для таких запросов
также работает. `ListSystemViews` даёт discovery-метаданные по view.

Текущие view: `sessions`, `session_metrics`, `resources`,
`backup_manifest`, `active_queries`, `database_sizes`, `table_sizes`,
`system_metrics`, `privileges`, `default_privileges`, `roles`,
`compaction_status`, `compaction_tables`, `compaction_runs`,
`compaction_errors`, `compaction_files`, `dml_queue`, `dml_wal`,
`table_partitions`.

## Граница PostgreSQL compatibility

PostgreSQL compatibility остаётся в PostgreSQL frontend. Типизированный
Flight API предоставляет реальные возможности сервера, а не PG-wire-заглушки:

- `mdp.*` → Flight SQL query и `ListSystemViews`;
- `SET mdp_*` → `GetSessionResources` / `SetSessionResources` и Flight SQL
  `SET`;
- пользователи и роли → typed user/role commands;
- backup/import/DML WAL/cancel/kill → typed admin commands;
- `pg_catalog` / `information_schema` → Flight SQL metadata commands;
- PostgreSQL `SHOW` / `SET` GUC, `DISCARD`, `DEALLOCATE`, command tags и
  transaction control остаются только PG-wire-совместимостью.

`GetCompatibilityInfo` показывает соответствие и статус для клиентов.

## Пример: typed reads и commands

```python
from pyarrow import flight
from mdtpdb_client import MdtpFlightClient
from mdtpdb.protocols.mdtp_flight import MdtpFlight_pb2 as api
from mdtpdb.protocols.mdtp_flight.protocol import (
    COMMAND_ACTION,
    pack_message,
    unpack_result,
)

client = MdtpFlightClient("grpc://127.0.0.1:8815")
client.login(user="admin", password="secret")
raw_client = client.client

info = raw_client.get_flight_info(
    flight.FlightDescriptor.for_command(
        pack_message(api.GetServerInfoRequest())
    )
)
table = raw_client.do_get(info.endpoints[0].ticket).read_all()

request = api.SetSessionResourcesRequest(threads=2)
action = flight.Action(COMMAND_ACTION, pack_message(request))
raw = next(raw_client.do_action(action)).body.to_pybytes()
result = unpack_result(raw, api.CommandResult)
```

Для typed-обновления используйте
`SetSessionResourcesRequest(memory_limit_bytes=..., threads=...)`, затем
`GetSessionResourcesRequest` для чтения effective/requested состояния.
SQL-вариант также работает через Flight SQL client.

Python-клиент предоставляет те же команды через `client.typed`:

```python
from mdtpdb_client import MdtpFlightClient

with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
    client.login(user="admin", password="secret", database="main")

    info = client.typed.get_server_info()
    print(info["api_version"], info["api_major"], info["supported_api_versions"])
    print(client.typed.get_session_resources())
    client.typed.set_session_resources(threads=2)
    print(client.typed.get_session_resources())
```

`MdtpFlightClient.typed` содержит read-хелперы (`get_server_info`,
`list_system_views`, `list_users`, `get_user`, `list_roles`, `get_role`,
`get_settings`, `get_session_resources`, `get_compatibility_info`) и typed
mutations (`set_session_resources`, `create_user`, `drop_user`,
`set_password`, `create_role`, `drop_role`, `grant_role`, `revoke_role`,
`alter_default_privileges`, `backup_metadata`, `import_duckdb`,
`reset_dml_wal`, `cancel_query`, `kill_session`, `compact`). Для произвольных
запросов используйте `client.typed.read(request)` /
`client.typed.command(request)`. Сгенерированные сообщения экспортируются как
`mdtpdb_client.MdtpFlight_pb2`.

## Legacy actions

Прежние custom Flight actions (`login`, `logout`, `health`, raw JSON
`create_user`, `compact`, `backup_metadata`, `cancel`, `kill`) остаются на
время миграции. Новым клиентам следует использовать typed commands выше.
Стандартные Flight SQL sessions продолжают использовать actions
`CreatePreparedStatement`, `ClosePreparedStatement`, `SetSessionOptions`,
`GetSessionOptions` и `CloseSession`. Legacy actions не версионируются и
объявлены deprecated для новых возможностей; новые возможности идут через
typed v1 API и его политику версионирования.
