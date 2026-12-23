# Совместимость интерфейсов

У MDTPDB два основных клиентских интерфейса — PostgreSQL wire и Arrow
Flight — при этом Flight предоставляет два разных контракта: стандартный
Flight SQL и типизированный MDTPDB API `mdtpdb.flight`.

Статусы:

- ✅ — доступно напрямую;
- 🟡 — доступно частично, с оговорками или через другой контракт;
- ❌ — недоступно;
- — — не применимо к этому интерфейсу.

Матрица описывает текущее состояние ветки `feature/ansodp-api`; при
добавлении или изменении команды строку нужно обновлять здесь же.

## Подключение и сессия

| Возможность | PostgreSQL wire | Flight SQL | Typed MDTP Flight | Комментарий |
|---|---|---|---|---|
| Парольная аутентификация | ✅ | ✅ | ✅ | Flight SQL: Basic handshake или Bearer; typed использует ту же сессию. |
| TLS | ✅ | ✅ | ✅ | Настраивается на listener. |
| Сессия на соединение | ✅ | ✅ | ✅ | PostgreSQL connection → Flight session; Flight SQL session отдельная. |
| Catalog/schema в контексте сессии | ✅ | ✅ | 🟡 | PG: база из подключения; Flight SQL: `SetSessionOptions`; typed API наследует сессию, отдельной команды нет. |
| Cancel running query | ✅ | 🟡 | ✅ | PG: CancelRequest/`mdp_cancel`; Flight SQL: `CancelFlightInfo` (ограничен ticket); typed: `CancelQuery`. |
| Kill session | ✅ | ❌ | ✅ | PG: `mdp_kill`; typed: `KillSession`. |
| Session resources (memory/threads) | ✅ | ✅ | ✅ | `SET mdp_memory_limit`/`mdp_threads`; typed: `GetSessionResources` / `SetSessionResources`. |
| Закрытие сессии | ✅ | ✅ | 🟡 | PG: disconnect; Flight SQL: `CloseSession`; typed API использует стандартный `CloseSession`. |
| Server settings: чтение | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp.settings` (superuser, curated); typed: `GetSettings`. |
| Server settings: изменение | ❌ | ❌ | ❌ | Runtime SetSetting отсутствует; PG `SET` GUC — no-op. |

## SQL и данные

| Возможность | PostgreSQL wire | Flight SQL | Typed MDTP Flight | Комментарий |
|---|---|---|---|---|
| SELECT / Arrow streaming | ✅ | ✅ | ❌ | Typed API — управляющий, не SQL-клиент. |
| DDL каталога | ✅ | ✅ | ❌ | Flight SQL: `CommandStatementUpdate`; DDL идёт через общий dispatcher. |
| CTAS | ✅ | ✅ | ❌ | `CREATE TABLE ... AS SELECT`; request-id одинаково поддержан. |
| DML INSERT/UPDATE/DELETE | ✅ | ✅ | ❌ | PG: async DML + WAIT; Flight SQL update: синхронно ждёт результат. |
| Временные таблицы | ✅ | ❌ | ❌ | Flight SQL update path пока не создаёт session temp tables. |
| Prepared statements и bind-параметры | ✅ | ✅ | ❌ | Flight SQL: query — один набор параметров; update — несколько. |
| Транзакции | 🟡 | ❌ | ❌ | PG принимает BEGIN/COMMIT как compatibility-теги; реальных транзакций нет. Savepoints отсутствуют. |
| PostgreSQL compatibility SQL | ✅ | ❌ | ❌ | `SHOW`/`SET` GUC, `DISCARD`, `DEALLOCATE`, command tags, `pg_catalog`/`information_schema`. |
| `mdp_*()` SQL info functions | ✅ | ✅ | 🟡 | Поддержан только одиночный `SELECT func()` / `SELECT func() AS alias`; несколько функций в одном SELECT пока нет. |
| `mdp.*` system views через SQL | ✅ | ✅ | 🟡 | Typed: `ListSystemViews` + отдельные typed-команды, не произвольный SQL. |
| Catalog/schema/table metadata | ✅ | ✅ | ❌ | PG: pg_catalog/information_schema; Flight SQL: `GetCatalogs`, `GetDbSchemas`, `GetTables`, `GetTableTypes`. |
| SQL info / capabilities | 🟡 | ✅ | ✅ | PG: `mdp_*()`; Flight SQL: `GetSqlInfo`; typed: `GetServerInfo`, `GetCompatibilityInfo`. |
| Bulk Arrow ingest | ❌ | ✅ | ❌ | Flight SQL: `CommandStatementIngest`; legacy Flight `put` также доступен. |

## Пользователи, роли, права

| Возможность | PostgreSQL wire | Flight SQL | Typed MDTP Flight | Комментарий |
|---|---|---|---|---|
| Создание/удаление пользователя, пароль | ✅ | ✅ | ✅ | PG/Flight SQL: SQL UPDATE; typed: `CreateUser`, `DropUser`, `SetPassword`. |
| Список пользователей | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp.users`; typed: `ListUsers`, `GetUser`. |
| Управление ролями | ✅ | ✅ | ✅ | PG/Flight SQL: SQL UPDATE; typed: `CreateRole`, `DropRole`, `GrantRole`, `RevokeRole`. |
| Список ролей и членство | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp.roles`; typed: `ListRoles`, `GetRole`. |
| Объектные привилегии `GRANT`/`REVOKE` | ✅ | ✅ | ❌ | Flight SQL: стандартный `CommandStatementUpdate`; typed не дублирует. |
| Default privileges | ✅ | ✅ | ✅ | PG: `mdp_alter_default_privileges`; Flight SQL: SQL parser; typed: `AlterDefaultPrivileges`. |
| Compatibility info | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp.compatibility`; typed: `GetCompatibilityInfo`. |

## Администрирование и эксплуатация

| Возможность | PostgreSQL wire | Flight SQL | Typed MDTP Flight | Комментарий |
|---|---|---|---|---|
| Backup metadata | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp_backup_metadata()`; typed: `BackupMetadata`; legacy Flight JSON также доступен. |
| Import DuckDB | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp_import_duckdb()`; typed: `ImportDuckDB`. |
| Reset DML WAL | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp_dml_wal_reset()`; typed: `ResetDmlWal`. |
| Manual compaction | ❌ | ✅ | ✅ | Flight SQL: `mdp_compact()`; typed: `Compact`; legacy Flight JSON также доступен. |
| Cancel/kill | ✅ | ✅ | ✅ | PG/Flight SQL: SQL-функции; typed: `CancelQuery`, `KillSession`; Flight SQL также имеет `CancelFlightInfo`. |
| Health/server info | ❌ | ❌ | ✅ | Typed: `GetServerInfo`; legacy Flight `health` также доступен. |
| System views discovery | ❌ | ❌ | ✅ | Typed: `ListSystemViews`. |
| Backup manifest | ✅ | ✅ | ❌ | Через SQL: `mdp.backup_manifest`. |

## Legacy Flight API

На том же listener пока сохранены transitional-пути:

- raw SQL в `FlightDescriptor.command`;
- JSON actions `login`, `health`, `create_user`, `compact`, `backup_metadata`,
  `cancel`, `kill`.

Они не являются отдельной колонкой матрицы: для нового кода основной путь —
Flight SQL для SQL и `mdtpdb.flight` для typed-управления. Legacy actions
оставлены для совместимости и последующей миграции.

## Где сейчас реальные разрывы

Приоритеты для работы над доступностью:

1. **`mdp_*()` в одном SELECT**: поддержать комбинации info-функций в PG и
   Flight SQL, а не только одиночный вызов.
2. **Временные таблицы через Flight SQL**: добавить поддержку `CREATE TEMP
   TABLE` и связанных DDL в Flight SQL update path.
3. **System views в metadata discovery**: решить, должны ли `mdp.*`
   появляться в `GetTables`/дереве объектов DBeaver, либо оставаться только
   SQL-доступными.
4. **Health/server info в SQL**: вывести health/server info на стандартную
   SQL-поверхность для DBeaver; пока это typed/legacy-only.
5. **System view discovery в SQL**: вывести `ListSystemViews` как
   `mdp.system_views` или эквивалент.
6. **Legacy JSON actions**: мигрировать оставшиеся сценарии на typed/SQL API
   и удалить transitional-пути после стабилизации.
7. **Транзакции/savepoints/Substrait**: долгосрочные возможности, не
   заявляются стандартным Flight SQL-слоем.

PG GUC compatibility (`SHOW`/`SET`, `DISCARD`, `DEALLOCATE`, command tags)
предлагается оставить только в PostgreSQL wire: это не бизнес-возможности
сервера, а compatibility-слой для инструментов.
