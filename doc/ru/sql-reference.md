# MDTPDB: справочник SQL

**Текущая версия: 0.1.12 · DuckDB 1.5.4.**

У MDTPDB нет собственного SQL-движка или диалекта. Запросы исполняет DuckDB
1.5.4 в процессе сессии. Слой MDTPDB добавляет команды каталога, проверку
прав, переписывание таблиц/view и функции/view `mdtpdb.*`. Путь запроса
описан в [архитектуре](arch.md#путь-запроса).

Здесь перечислены только команды и функции MDTPDB, поддерживаемые в текущей
версии. Общий SQL и функции см. в разделе диалекта DuckDB ниже.

## 1. Команды каталога и объектов

| Команда | Пример | Примечание |
|---|---|---|
| `CREATE DATABASE [IF NOT EXISTS] <name> [LOCATION '<path>']` | `CREATE DATABASE demo;` | При настроенных пользователях — только суперпользователь |
| `CREATE SCHEMA [IF NOT EXISTS] <name>` | `CREATE SCHEMA sales;` | Нужен `CREATE` на базе |
| `CREATE VIEW <name> AS <select>` | `CREATE VIEW sales.big AS SELECT ...` | Создатель должен читать все базовые таблицы/view |
| `CREATE EXTERNAL TABLE <name> STORED AS PARQUET LOCATION '<path>'` | `CREATE EXTERNAL TABLE events STORED AS PARQUET LOCATION '/data/events';` | Нужен `CREATE` на схеме; read-only; Hive-папки `key=value` выводятся как колонки партиций |
| `REGISTER TABLE <name> FROM '<path>'` | `REGISTER TABLE events FROM '/data/events';` | Регистрирует существующую parquet-папку |
| `DROP TABLE [IF EXISTS] <name>` | `DROP TABLE sales.copy;` | Нужен `DELETE` на таблице |
| `DROP VIEW [IF EXISTS] <name>` | `DROP VIEW sales.big;` | Нужен `DELETE` на view |
| `SHOW DATABASES` / `SHOW SCHEMAS` / `SHOW TABLES` | `SHOW TABLES;` | Списки каталога |
| `CREATE USER <name> WITH PASSWORD '<password>' [SUPERUSER]` | `CREATE USER alice WITH PASSWORD 'initial';` | Суперпользователь; новый пользователь меняет пароль при первом входе |
| `ALTER USER current_user WITH PASSWORD '<password>'` | `ALTER USER current_user WITH PASSWORD 'new';` | Смена своего пароля; суперпользователь может изменить чужой |

`CREATE DATABASE` создаёт запись каталога и папку данных. `CREATE SCHEMA`,
`CREATE VIEW`, `CREATE EXTERNAL TABLE` и `REGISTER TABLE` доступны на
PostgreSQL-порту.

## 2. Запросы и изменение данных

| Команда | Пример | Примечание |
|---|---|---|
| `SELECT` | `SELECT region, sum(amount) FROM sales GROUP BY region` | Полный DuckDB `SELECT`: JOIN, подзапросы, CTE, окна, `QUALIFY`, set operations, `PIVOT`, `UNNEST` и т.д. |
| `WITH` (CTE) | `WITH x AS (SELECT ...) SELECT * FROM x` | Имена CTE перекрывают таблицы каталога в своём SQL scope |
| `CREATE TEMP TABLE ... AS SELECT` | `CREATE TEMP TABLE top AS SELECT * FROM sales` | Локально для сессии; источники переписываются |
| `CREATE TEMP TABLE <name> (<columns>)` | `CREATE TEMP TABLE top (id INT, amount DOUBLE)` | Локально для сессии |
| `CREATE [OR REPLACE] TABLE ... AS SELECT` | `CREATE TABLE archive AS SELECT * FROM temp_table` | Пишет parquet и регистрирует таблицу; нужен `CREATE` на схеме |
| `INSERT` | `INSERT INTO top SELECT * FROM sales` | Только временные таблицы |
| `UPDATE` | `UPDATE top SET amount = 0 WHERE ...` | Только временные таблицы |
| `DELETE` | `DELETE FROM top WHERE ...` | Только временные таблицы |
| `DESCRIBE` | `DESCRIBE sales;` | Переписывается как запрос |
| `SET` | `SET threads = 2;` / `SET mdtpdb_memory_limit = '2GB';` | Настройка сессии; `mdtpdb_*` обрабатывает сервер |
| `KILL '<session_id>'` | `KILL '8be7128d-...';` | Завершает свою сессию или любую под суперпользователем |

Один оператор на запрос. Транзакции (`BEGIN`/`COMMIT`/`ROLLBACK`) принимаются
как no-op; изоляции и отката нет.

## 3. Права

Права на объекты выдаются пользователю или роли:

```sql
GRANT SELECT ON TABLE demo.public.sales TO alice;
GRANT INSERT ON TABLE demo.public.sales TO alice;
GRANT CREATE ON SCHEMA public TO alice;
GRANT DELETE ON TABLE demo.public.sales TO alice;
GRANT CONNECT ON DATABASE demo TO alice;
GRANT SELECT ON VIEW demo.public.sales_v TO alice;

REVOKE SELECT ON TABLE demo.public.sales FROM alice;
```

Поддерживаются `SELECT`, `INSERT`, `CREATE`, `DELETE`, `CONNECT` и `ALL`.
Право на базу или схему действует на вложенные объекты. Суперпользователь
обходит гранты. Пользователь без грантов по умолчанию не имеет доступа.

View проверяются строго: гранта на view недостаточно, если вызывающий не может
читать все таблицы/view, на которые она ссылается. Это же правило действует
для вложенных view.

### Роли

Роли без входа — группы прав:

```sql
CREATE ROLE analysts;
GRANT analysts TO alice;
GRANT SELECT ON TABLE demo.public.sales TO analysts;
REVOKE analysts FROM alice;
DROP ROLE analysts;
```

Создавать, удалять и назначать роли может только суперпользователь. Участники
наследуют гранты ролей. Вложенные роли и `SET ROLE` не поддерживаются. См.
[руководство администратора](admin-guide.md#роли).

### Права по умолчанию

Используйте поддерживаемую функцию; стандартный `ALTER DEFAULT PRIVILEGES`
на PostgreSQL-порту не выставлен:

```sql
SELECT mdtpdb_alter_default_privileges(
  'GRANT', 'TABLES', 'SELECT', 'alice', 'admin', 'public'
);
SELECT mdtpdb_alter_default_privileges(
  'REVOKE', 'TABLES', 'SELECT', 'alice', 'admin', 'public'
);
```

Сигнатура: `(action, kind, privileges, grantee[, owner[, schema]])`, где
`kind` — `TABLES` или `SCHEMAS`, а получателем может быть пользователь или
роль.

## 4. Системные функции MDTPDB

Эти функции обслуживает MDTPDB, а не DuckDB:

| Функция | Результат / назначение |
|---|---|
| `mdtpdb_version()` | версия MDTPDB |
| `mdtpdb_session_id()` | UUID текущей Flight-сессии |
| `mdtpdb_current_user()` | аутентифицированный пользователь PostgreSQL |
| `mdtpdb_current_database()` | выбранная база или default из конфига |
| `mdtpdb_current_schema()` | текущая схема (`public`) |
| `mdtpdb_uptime_seconds()` | uptime сервера |
| `mdtpdb_catalog_version()` | версия снимка каталога |
| `mdtpdb_is_superuser()` | является ли пользователь суперпользователем |
| `mdtpdb_alter_default_privileges(...)` | управление правами по умолчанию |
| `mdtpdb_import_duckdb('<path>'[, '<database>'])` | импорт файла DuckDB; только суперпользователь |
| `mdtpdb_backup_metadata('<server-path>')` | копия каталога в отдельный DuckDB-файл; только суперпользователь |
| `mdtpdb_query('<sql>')` | исполнение внутреннего SQL с rewrite и проверкой прав |
| `mdtpdb_cancel('<session_id>')` | отмена выполняющегося запроса |
| `mdtpdb_kill('<session_id>')` | завершение сессии и её DuckDB-процесса |

Системные view (запрос `SELECT * FROM mdtpdb.<name>`):

```text
sessions, session_metrics, resources, backup_manifest, active_queries,
database_sizes, table_sizes, system_metrics, privileges,
default_privileges, roles, compaction_status, compaction_tables,
compaction_runs, compaction_errors, compaction_files
```

`privileges`, `default_privileges`, `roles`, storage и compaction view доступны
только суперпользователю.

## 5. Диалект DuckDB

Для самого SQL MDTPDB поддерживает **диалект DuckDB 1.5.4**. SELECT-выражения,
JOIN, CTE, оконные функции, агрегаты, scalar-функции, типы и большинство
возможностей DuckDB передаются в DuckDB, кроме запрещённых операций ниже.

Документация DuckDB 1.5:

- [DuckDB 1.5 documentation](https://duckdb.org/docs/1.5/)
- [SQL functions overview](https://duckdb.org/docs/1.5/sql/functions/overview)
- [SQL statements](https://duckdb.org/docs/1.5/sql/statements/overview)

Особенности использования DuckDB SQL через MDTPDB:

- таблицы каталога виртуальные и переписываются в чтение parquet;
- один оператор на запрос;
- `STRUCT`/`MAP` возвращаются JSON-текстом, `LIST` — PostgreSQL-массивом;
- `TIME`/`TIME WITH TIME ZONE` и `INTERVAL` кодируются как PostgreSQL
  `time`/`interval` пропатченным riffq; `TIMETZ` теряет исходный offset,
  потому что в Arrow у `Time64` нет timezone. `UINT64` возвращается как
  `numeric`; `TIMESTAMP_NS` ограничен микросекундной точностью PostgreSQL;
- файловые функции не входят в поддерживаемый диалект, хотя существуют в
  DuckDB.

Полный список функций для конкретной версии — в
[документации DuckDB 1.5](https://duckdb.org/docs/1.5/sql/functions/overview).

## 6. Что сейчас запрещено

Следующие операции отклоняются (`42501`, `0A000` или ошибка парсера):

- `ATTACH`, `DETACH`, `COPY`, `INSTALL`, `LOAD`, `EXPORT DATABASE`,
  `IMPORT DATABASE`;
- прямые файловые/табличные функции: `read_parquet`, `parquet_scan`,
  `read_csv`, `read_json`, `read_text`, `read_blob`, `glob`, `read_duckdb`,
  `sqlite_scan`, `postgres_scan`, `mysql_scan`, `delta_scan`, `iceberg_scan`
  и связанные metadata-функции;
- динамический SQL: `query`, `query_table`, `json_execute_serialized_sql`;
- профилирование/логирование: `enable_profiling`, `enable_logging`;
- постоянный `CREATE TABLE` без `AS SELECT`, `CREATE MACRO` и
  пользовательские функции;
- несколько операторов или скриптов в одном запросе;
- транзакции с реальной изоляцией и откатом;
- прямой доступ к системным view `mdtpdb.*` через Flight.

`mdtpdb_query('<sql>')` — поддерживаемый обходной путь для DuckDB SQL, который
иначе отклоняется DataFusion; rewrite и проверка прав всё равно применяются.

## Ссылки

- [Руководство пользователя](user-guide.md) — подключение, каталог, загрузка;
- [Архитектура](arch.md#путь-запроса) — путь запроса, rewrite и права;
- [Руководство администратора](admin-guide.md#роли) — роли и эксплуатация;
- [Загрузка данных](data-loading.md#импорт-базы-duckdb) — импорт DuckDB;
- [DuckDB 1.5 documentation](https://duckdb.org/docs/1.5/).
