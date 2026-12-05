# MDTPDB — руководство пользователя / user guide

Русская версия: [ниже](#русский). English version: [below](#english).

---

<a id="русский"></a>

# Русский

MDTPDB (Metadata-Driven Tabular Platform, DuckDB Backend) — платформа для
аналитической работы с табличными данными: каталог метаданных в DuckDB,
данные — папки с parquet-файлами. Каталог определяет, какие таблицы есть, где
лежат их данные и кому разрешён доступ; SQL переписывается по каталогу перед
выполнением. Пользователь подключается по протоколу PostgreSQL и пишет обычный
SQL (диалект DuckDB); данные загружаются по Arrow Flight.

> **Ранняя стадия разработки.** Проект активно развивается и **не
> рекомендуется для production**: API, схема каталога, поведение SQL и
> форматы на диске могут меняться без предупреждения; гарантий стабильности
> и безопасности пока нет.

Два порта:

| Порт | Протокол | Для чего |
|---|---|---|
| `pg_port` (по умолчанию 5432) | PostgreSQL wire | запросы, psql, BI-клиенты |
| `flight_port` (по умолчанию 8815) | Arrow Flight | загрузка данных, health, компактизация |

## 1. Быстрый старт

```powershell
cd C:\code\mdtpdb
.\.venv\Scripts\python.exe src\server.py
```

Что происходит при первом запуске:

1. если файла каталога (`data/system.db`) нет — он копируется из эталона
   `config/catalog_template.duckdb`;
2. создаётся база по умолчанию `main` с папкой `data/main` и схемой `public`;
3. поднимаются оба порта.

Остановка — `Ctrl+C`.

Сервер запускается из корня проекта: относительные пути в конфиге считаются
от текущего каталога.

## 2. Конфигурация

Файл по умолчанию — `config/server.yaml` (другой путь: `--config <файл>` или
переменная `MDTPDB_CONFIG`).

| Ключ | По умолчанию | Значение |
|---|---|---|
| `metadata_db` | `data/system.db` | файл каталога метаданных |
| `metadata_template` | `config/catalog_template.duckdb` | эталон пустого каталога |
| `default_db_name` | `main` | имя базы, создаваемой при пустом каталоге |
| `default_db_path` | `data/main` | папка этой базы |
| `host` | `0.0.0.0` | адрес обоих листенеров |
| `pg_port` | `5432` | порт PostgreSQL |
| `flight_port` | `8815` | порт Arrow Flight |
| `compaction.*` | см. раздел 9 | фоновая компактизация |
| `sessions.max_sessions` | `8` | одновременных сессий |
| `sessions.memory_fraction` | `0.8` | доля памяти сервера для сессий |
| `sessions.resource_shares` | `5` | на сколько долей делятся ресурсы |
| `sessions.memory_per_session_mb` | `0` | фиксированный размер доли в МБ (0 = авто) |
| `sessions.threads_per_session` | `0` | ядер на долю (0 = авто) |
| `sessions.idle_timeout_seconds` | `900` | закрыть процесс сессии после простоя (0 = никогда) |
| `sessions.storage_dir` | `data/sessions` | каталог DuckDB-файлов сессий |

Переменные окружения (разовый bootstrap, не для постоянной настройки):

| Переменная | Назначение |
|---|---|
| `MDTPDB_CONFIG` | путь к YAML-конфигу |
| `MDTPDB_USER` / `MDTPDB_PASSWORD` | создать или обновить пользователя |
| `MDTPDB_SUPERUSER` | `1`/`true` — сделать этого пользователя суперпользователем |
| `MDTPDB_DB_NAME` / `MDTPDB_DB_PATH` | создать базу с заданным именем и путём |

Аутентификация: пока в каталоге нет пользователей, вход открыт (в лог пишется
предупреждение). Как только пользователь создан, пароль требуется и на
PostgreSQL-порту, и на Flight.

Ресурсы сессий делятся на `resource_shares` долей (по умолчанию 5). Пока
одновременно выполняющихся запросов не больше долей, каждая сессия получает
одну долю — свой `memory_limit` и `threads` в DuckDB. Если запросов больше,
искусственное деление отключается: память сессии остаётся на уровне дефолта
DuckDB (80% RAM), а ядра делятся между активными запросами
(`cpus // active_queries`), чтобы суммарный пул потоков не превышал ядра.
`memory_per_session_mb` и `threads_per_session` задают размер доли вручную.
Посмотреть план и текущую загрузку можно в `mdtpdb.resources` и в `health`.

Запросить больше ресурсов можно командой (нужно право `CONNECT` на базу или
суперпользователь):

```sql
SET mdtpdb_memory_limit = '2GB';   -- память на сессию
SET mdtpdb_threads = 4;            -- ядра на сессию
SET mdtpdb_memory_limit = 'auto';  -- вернуть автоматическую долю
SET mdtpdb_threads = 0;            -- вернуть автоматические ядра
```

Право выдаётся так: `GRANT CONNECT ON DATABASE analytics TO alice`.
Без права — ошибка `42501`. Команда возвращает действующие лимиты и режим.

## 3. Подключение

psql:

```bash
psql "host=127.0.0.1 port=5432 user=admin dbname=analytics"
```

Python (psycopg):

```python
import psycopg

with psycopg.connect(
    "postgresql://admin:secret@127.0.0.1:5432/analytics",
    connect_timeout=5,
) as conn:
    with conn.cursor() as cur:
        cur.execute("select count(*) from events")
        print(cur.fetchall())
```

Имя базы в строке подключения должно существовать в каталоге (например,
`main` или созданная ранее). В riffq 0.4.1 неизвестная база отклоняется при
подключении, поэтому сначала подключитесь к `main` и выполните
`CREATE DATABASE`, а затем переподключитесь к новой базе.

## 4. Команды каталога

Выполняются через PostgreSQL-порт и меняют каталог метаданных.

```sql
-- базы и схемы
CREATE DATABASE analytics;                       -- папка data/analytics
CREATE DATABASE analytics LOCATION 'C:/data/analytics';
CREATE SCHEMA ingest;

-- регистрация таблицы из готовой папки с parquet
CREATE EXTERNAL TABLE trips
STORED AS PARQUET LOCATION 'C:/data/trips';
CREATE EXTERNAL TABLE ingest.trips
LOCATION 'C:/data/trips';

-- вьюхи
CREATE VIEW recent AS
SELECT * FROM trips WHERE pickup_date >= DATE '2024-01-01';

-- удаление
DROP TABLE IF EXISTS trips;
DROP VIEW IF EXISTS recent;

-- права
GRANT SELECT ON trips TO alice;
GRANT SELECT, INSERT ON trips TO alice;
GRANT CREATE ON SCHEMA public TO alice;
GRANT DELETE ON DATABASE analytics TO alice;

-- состояние
SHOW DATABASES;
SHOW SCHEMAS;
SHOW TABLES;
```

Правила:

- `CREATE DATABASE` без `LOCATION` создаёт папку `data/<имя>`;
- в новой базе сразу есть схема `public`;
- `CREATE EXTERNAL TABLE … STORED AS PARQUET LOCATION '<папка>'` не копирует
  данные — только читает колонки из папки (`**/*.parquet`, объединение схем по
  имени) и записывает путь в каталог; `STORED AS PARQUET` можно опустить;
- одна команда за запрос.

## 5. Загрузка данных (Flight)

```python
import pyarrow as pa
from mdtpdb.protocols.flight_client import MdtpFlightClient

flight = MdtpFlightClient("grpc://127.0.0.1:8815")
flight.login(user="admin", password="secret", database="analytics")

table = pa.table({
    "id": [1, 2, 3],
    "name": ["alpha", "beta", "gamma"],
    "amount": [1.5, 2.5, 3.5],
})

result = flight.put(table, "events", database="analytics", mode="append")
print(result)
```

Ответ:

```python
{
  "database": "analytics", "schema": "public", "table": "events",
  "location": "data/analytics/public/events",
  "file": "part-1d131c7dadcf.parquet",
  "rows": 3, "columns": 3,
  "registered": True,      # таблица появилась в каталоге впервые
  "mode": "append",
}
```

Режимы:

- `mode="append"` (по умолчанию) — добавить файл к таблице;
- `mode="overwrite"` — заменить данные таблицы (манифест меняется атомарно,
  старые файлы удалит компактизация после `grace_seconds`).

Если в каталоге есть пользователи, `put` требует активной сессии (`login`).
Права: `CREATE` на схему для новой таблицы, `INSERT` для существующей.

Готовый пример: [`tools/flight_demo.py`](../tools/flight_demo.py) — health,
login, загрузка Arrow-таблицы, запросы в Arrow/pandas, повторный запуск с
`--mode append`/`overwrite`:

```powershell
.\.venv\Scripts\python.exe tools\flight_demo.py --uri grpc://192.168.0.195:58815 `
    --user admin --password secret --database demo
```

## 6. Запросы

```sql
SELECT * FROM events;
SELECT region, sum(amount) FROM events GROUP BY region;
SELECT e.id, c.name FROM events e JOIN customers c ON e.customer_id = c.id;

-- временная таблица сессии
CREATE TEMP TABLE top AS SELECT * FROM events ORDER BY amount DESC LIMIT 10;
SELECT * FROM top;
```

Временные таблицы хранятся в DuckDB-файле сессии, поэтому переживают
приостановку процесса по простою (см. раздел 10).

Таблицы каталога прозрачно заменяются на чтение parquet — пути и файлы
пользователю знать не нужно.

### Сохранение временной таблицы

Результат запроса можно сделать постоянной таблицей:

```sql
CREATE TEMP TABLE tmp AS SELECT * FROM events WHERE amount > 100;
CREATE TABLE events_archive AS SELECT * FROM tmp;
```

Или сразу `CREATE TABLE events_archive AS SELECT …` (без промежуточной
временной таблицы). Данные пишет сам процесс сессии через DuckDB
`COPY … TO parquet` — в родительский процесс они не пересылаются; каталог
получает только имя файла. Нужен грант `CREATE` на схему. Повторное имя — ошибка `42P07`;
`CREATE TABLE IF NOT EXISTS` ничего не делает, если таблица уже есть;
`CREATE OR REPLACE TABLE` заменяет данные. `CREATE TABLE` без `AS SELECT`
по-прежнему не поддерживается.

Разрешено: `SELECT`/`UNION`, `CREATE TEMP TABLE … AS SELECT`, `DROP` временных
таблиц, `INSERT`/`UPDATE`/`DELETE` только по временным, `SHOW`, `DESCRIBE`,
`EXPLAIN`, `SET`, `PRAGMA`.

Запрещено: `ATTACH`, `COPY`, `INSTALL`, `LOAD`, прямое чтение файлов
(`read_parquet`, `read_csv`, …) — обход каталога закрыт.

## 7. Права

Права: `SELECT`, `INSERT`, `CREATE`, `DELETE`, `ALL`.
Объект гранта: таблица, схема или база — грант на предка действует на всё
вложенное.

- суперпользователь может всё;
- если пользователю не выдан ни один грант, доступ открыт (переходный режим);
- `do_put` → `INSERT`/`CREATE`; `DROP` → `DELETE`; `CREATE VIEW` → `CREATE`;
  ручная компактизация → суперпользователь.

### Права по умолчанию

Штатная команда — функция `mdtpdb_alter_default_privileges`. Она задаёт
права для объектов, которые появятся позже:

```sql
SELECT mdtpdb_alter_default_privileges(
    'GRANT', 'TABLES', 'SELECT', 'alice', 'bob', 'public');
```

| Аргумент | Значение |
|---|---|
| действие | `GRANT` или `REVOKE` |
| вид | `TABLES` (таблицы и вьюхи) или `SCHEMAS` |
| права | через запятую: `'SELECT, INSERT'`, `'ALL'` |
| получатель | имя пользователя |
| владелец | чьи будущие объекты; `''` — текущий пользователь |
| схема | `''` — все схемы текущей базы |

После этого каждая новая таблица или вьюха, созданная `bob` в `public`,
получит грант `SELECT` для `alice`. Уже существующие объекты не меняются.

- владелец или суперпользователь может задать `FOR ROLE` через аргумент
  владельца; чужой владелец — ошибка `42501`;
- без схемы шаблон действует на все схемы текущей базы;
- права: для `TABLES` — `SELECT`, `INSERT`, `DELETE`, `ALL`; для `SCHEMAS` —
  `USAGE`, `CREATE`, `ALL`;
- `REVOKE` удаляет шаблон; уже выданные гранты остаются;
- шаблоны хранятся в каталоге и переживают рестарт.

Синтаксис `ALTER DEFAULT PRIVILEGES` пока не поддерживается PG-фронтендом
(riffq/DataFusion отклоняет его до MDTPDB), поэтому используйте функцию.

## 8. Вьюхи

`CREATE VIEW` сохраняет SQL в каталоге. При запросе вьюха подставляется
подзапросом с переписыванием таблиц:

```sql
CREATE VIEW big AS SELECT id FROM events WHERE amount > 100;
SELECT * FROM big;
```

Ограничение: у вьюх нет сохранённых колонок, поэтому
`information_schema.columns` для них пуст; грант на вьюху не выдаётся —
используйте грант на схему.

## 9. Компактизация

Если данные загружаются мелкими блоками, копится много мелких файлов. Фоновый
воркер склеивает их в крупные (`merged-*.parquet`).

```yaml
compaction:
  enabled: true
  interval_seconds: 60
  min_file_size_mb: 32      # файлы меньше — мелкие
  min_files: 4              # сколько нужно, чтобы начать
  target_file_size_mb: 128  # размер результата
  grace_seconds: 300        # когда удалять старые файлы
```

Ручной запуск:

```python
flight = MdtpFlightClient("grpc://127.0.0.1:8815")
flight.login(user="admin", password="secret")

flight.compact(database="analytics", table="events")   # одна таблица
flight.compact(database="analytics")                  # вся база
```

Ручной запуск работает и при `enabled: false`, игнорирует порог `min_files`
(достаточно двух мелких файлов), но уважает `grace_seconds`. При настроенных
пользователях требует суперпользователя.

## 10. Мониторинг сессий

Служебная схема `mdtpdb` показывает запущенные сессии и их метрики:

```sql
SELECT session_id, user_name, database_name, schema_name, client,
       started_at, state, current_query, last_query, queries
FROM mdtpdb.sessions;

SELECT * FROM mdtpdb.session_metrics;

SELECT s.user_name, m.read_bytes, m.write_bytes
FROM mdtpdb.sessions s
JOIN mdtpdb.session_metrics m USING (session_id);
```

`mdtpdb.sessions`:

| Колонка | Значение |
|---|---|
| `session_id` | идентификатор сессии |
| `user_name`, `database_name`, `schema_name` | контекст подключения |
| `client` | адрес клиента (для PG — `ip:port`) |
| `started_at` | время старта сессии |
| `state` | `running` (выполняется запрос) или `idle` |
| `current_query` | текущий запрос (или NULL) |
| `last_query` | последний завершённый запрос |
| `queries` | сколько запросов выполнено |
| `memory_limit_bytes`, `threads` | действующие лимиты сессии |
| `resource_mode` | `share` (доля), `os` (деление у ОС) или `requested` |
| `requested_memory_bytes`, `requested_threads` | запрошенные пользователем лимиты |
| `current_query_started_at` | когда начался текущий запрос |

`mdtpdb.resources` — одна строка с настройками: всего памяти и ядер,
`resource_shares`, размер доли, лимиты режима `os`, `max_sessions`,
`active_sessions`, `active_queries`.

`mdtpdb.session_metrics` — накопительные счётчики процесса сессии:
`read_bytes`, `write_bytes`, `read_ops`, `write_ops` (реальные счётчики ОС:
Windows `GetProcessIoCounters`, Linux `/proc/self/io`).

Права: обычный пользователь видит только свои сессии, суперпользователь — все.
Долгий запрос не блокирует мониторинг: запросы разных подключений
обрабатываются параллельно.

### Приостановка простаивающих сессий

Временные таблицы сессии хранятся в отдельном DuckDB-файле
`<sessions.storage_dir>/<session_id>/session.duckdb`. Если сессия не
выполняла запросов дольше `sessions.idle_timeout_seconds` (по умолчанию
900 секунд, `0` — не приостанавливать), процесс сессии закрывается и
освобождает память. При следующем запросе процесс открывается заново,
файл переоткрывается — временные таблицы остаются на месте.

При выходе клиента каталог сессии удаляется; каталоги, оставшиеся после
падения сервера, удаляются при старте и периодической уборкой.

### Остановка запроса

Найдите выполняющийся запрос и отмените его:

```sql
SELECT session_id, user_name, current_query
FROM mdtpdb.sessions
WHERE state = 'running';

SELECT mdtpdb_cancel('<session_id>');
```

Ответ: `session_id`, `user_name`, `cancelled`. Если сессия простаивает —
`cancelled = false`; неизвестный id — ошибка `42704`; чужую сессию может
отменить только суперпользователь (иначе `42501`). Клиент отменённого
запроса получает `57014: canceling statement due to user request`, сама
сессия остаётся рабочей. Через Flight: `client.cancel('<session_id>')`.

## 11. Состояние сервера

```python
print(flight.health())
```

```python
{
  "status": "ok", "version": "0.0.1", "uptime_seconds": 125.4,
  "sessions": 1, "catalog_snapshot": 7, "databases": 2,
  "queries": 42, "errors": 1,
  "compaction": {"runs": 4, "tables_compacted": 2, "files_removed": 8,
                 "files_added": 2, "last_run": 1796367327.2},
}
```

## 12. Ошибки

| SQLSTATE | Когда |
|---|---|
| `42P01` | таблица/вьюха не найдена |
| `42P07` | таблица с таким именем уже существует |
| `42501` | нет прав или запрещён прямой доступ к файлу |
| `3D000` | база не найдена / не выбрана |
| `3F000` | схема не найдена |
| `0A000` | оператор не поддержан |
| `42601` | синтаксическая ошибка |
| `53300` | превышен лимит числа сессий |
| `22023` | некорректный запрос ресурсов (`SET mdtpdb_*`) |
| `57P03` | каталог ещё не готов (сессия стартовала раньше снапшота) |

## 13. Поддерживаемые типы и функции

Полный справочник: [sql-reference.md](sql-reference.md) — операторы, команды
каталога, таблица типов (DuckDB → PostgreSQL → Arrow/parquet) и все функции
DuckDB 1.5.4 с ограничениями ([приложение](functions-appendix.md)).

Коротко: доступны типы и функции DuckDB, но постоянные таблицы только
читаются, файловые функции заблокированы, а `TIME`/`INTERVAL` в PG-результате
теряются.

### Сложные типы

| Тип DuckDB | PG-порт | Flight |
|---|---|---|
| `LIST` / `T[]` | `text[]` (1015): элементы-строки; вложенные — JSON-строки | нативный `list` |
| `STRUCT` | JSON-текст (`text`, 25) | нативный `struct` |
| `MAP` | JSON-объект текстом (`text`, 25) | нативный `map` |
| `JSON` | `text` (25), функции `json_extract`/`json_type` работают | `string` |

```sql
SELECT [1, 2, 3] AS arr,
       struct_pack(a := 1, b := 'x') AS st,
       map(['k'], [10]) AS mp,
       '{"a": 1}'::JSON AS doc;

SELECT arr[1], len(arr), st.a, mp['k'], json_extract(doc, '$.a') FROM ...;
```

`DESCRIBE` показывает реальные типы (`VARCHAR[]`, `STRUCT(...)`,
`MAP(...)`, `JSON`). Литералы `{'a': 1}` и `MAP {'k': 1}` PG-парсер не
принимает — используйте `struct_pack()`/`map()` или загружайте через Flight.

## 14. Ограничения

- нет транзакций: `BEGIN`/`COMMIT`/`ROLLBACK` принимаются, но ничего не делают;
- постоянные таблицы только читаются; запись — через `do_put` или
  временные таблицы (`CREATE TEMP TABLE … AS SELECT`);
- после `overwrite` старые файлы лежат до ближайшего прохода компактизации;
- `DROP TABLE` внешней таблицы (зарегистрированной из чужой папки) не удаляет
  файлы;
- TTL нет, но простаивающие сессии приостанавливаются
  (`sessions.idle_timeout_seconds`);
- доли не перераспределяются: простаивающая сессия не отдаёт свою долю, а при
  превышении числа долей память не резервируется — каждая сессия может занять
  до 80% RAM, и за это отвечает ОС;
- пути `LOCATION` не ограничены разрешённым корнем — доверяйте конфигурации.

---

<a id="english"></a>

# English

MDTPDB (Metadata-Driven Tabular Platform, DuckDB Backend) is an analytical
platform for tabular data: metadata lives in a DuckDB catalog, data lives in
folders of parquet files. The catalog defines which tables exist, where their
data lives and who may access it; SQL is rewritten from the catalog before
execution. Users connect over the PostgreSQL wire protocol and write plain SQL
(DuckDB dialect); data is loaded over Arrow Flight.

> **Early-stage project.** MDTPDB is under active development and is **not
> recommended for production use**: APIs, the catalog schema, SQL behavior and
> on-disk formats may change without notice, and no stability or security
> guarantees are provided yet.

Two ports:

| Port | Protocol | Purpose |
|---|---|---|
| `pg_port` (default 5432) | PostgreSQL wire | queries, psql, BI clients |
| `flight_port` (default 8815) | Arrow Flight | data loading, health, compaction |

## 1. Quick start

```powershell
cd C:\code\mdtpdb
.\.venv\Scripts\python.exe src\server.py
```

On the first start the server:

1. copies the empty catalog template (`config/catalog_template.duckdb`) to
   `data/system.db` if the catalog file does not exist;
2. creates the default database `main` (folder `data/main`, schema `public`);
3. binds both ports.

Stop it with `Ctrl+C`.

Run the server from the project root: relative config paths resolve against the
current directory.

## 2. Configuration

Default file: `config/server.yaml` (override with `--config <file>` or the
`MDTPDB_CONFIG` environment variable).

| Key | Default | Meaning |
|---|---|---|
| `metadata_db` | `data/system.db` | metadata catalog file |
| `metadata_template` | `config/catalog_template.duckdb` | empty catalog template |
| `default_db_name` | `main` | database created for an empty catalog |
| `default_db_path` | `data/main` | its data folder |
| `host` | `0.0.0.0` | bind address for both listeners |
| `pg_port` | `5432` | PostgreSQL port |
| `flight_port` | `8815` | Arrow Flight port |
| `compaction.*` | see section 9 | background compaction |
| `sessions.max_sessions` | `8` | concurrent sessions |
| `sessions.memory_fraction` | `0.8` | share of server RAM for sessions |
| `sessions.resource_shares` | `5` | how many shares resources are split into |
| `sessions.memory_per_session_mb` | `0` | fixed share size in MB (0 = auto) |
| `sessions.threads_per_session` | `0` | threads per share (0 = auto) |
| `sessions.idle_timeout_seconds` | `900` | close an idle session process after this time (0 = never) |
| `sessions.storage_dir` | `data/sessions` | directory for per-session DuckDB files |

Environment variables (one-shot bootstrap, not ongoing configuration):

| Variable | Meaning |
|---|---|
| `MDTPDB_CONFIG` | path to the YAML config |
| `MDTPDB_USER` / `MDTPDB_PASSWORD` | create or update a catalog user |
| `MDTPDB_SUPERUSER` | `1`/`true` — make that user a superuser |
| `MDTPDB_DB_NAME` / `MDTPDB_DB_PATH` | create a database with this name/path |

Authentication: while the catalog has no users, everyone can connect (a warning
is logged). Once a user exists, a password is required on both the PostgreSQL
port and Flight.

Session resources are split into `resource_shares` shares (5 by default). While
the number of concurrently executing queries does not exceed the shares, each
session gets one share — its own DuckDB `memory_limit` and `threads`. Beyond
that, the artificial split is disabled: session memory stays at the DuckDB
default (80% of RAM), while cores are divided between active queries
(`cpus // active_queries`) so the total thread pool does not exceed the cores.
`memory_per_session_mb` / `threads_per_session` set the share size manually.
The plan and current load are visible in `mdtpdb.resources` and in `health`.

A user may request more resources for their session (requires the `CONNECT`
privilege on the database or a superuser):

```sql
SET mdtpdb_memory_limit = '2GB';   -- per-session memory
SET mdtpdb_threads = 4;            -- per-session threads
SET mdtpdb_memory_limit = 'auto';  -- back to the automatic share
SET mdtpdb_threads = 0;            -- back to automatic threads
```

Grant the privilege with: `GRANT CONNECT ON DATABASE analytics TO alice`.
Without it the command fails with `42501`. The command returns the effective
limits and the resource mode.

## 3. Connecting

psql:

```bash
psql "host=127.0.0.1 port=5432 user=admin dbname=analytics"
```

Python (psycopg):

```python
import psycopg

with psycopg.connect(
    "postgresql://admin:secret@127.0.0.1:5432/analytics",
    connect_timeout=5,
) as conn:
    with conn.cursor() as cur:
        cur.execute("select count(*) from events")
        print(cur.fetchall())
```

The database name in the connection string must exist in the catalog (for
example `main` or a previously created database). riffq 0.4.1 rejects an
unknown database at connect time, so connect to `main` first, run
`CREATE DATABASE`, then reconnect to the new database.

## 4. Catalog commands

They run over the PostgreSQL port and change the metadata catalog.

```sql
-- databases and schemas
CREATE DATABASE analytics;                       -- folder data/analytics
CREATE DATABASE analytics LOCATION 'C:/data/analytics';
CREATE SCHEMA ingest;

-- register a table from an existing parquet folder
CREATE EXTERNAL TABLE trips
STORED AS PARQUET LOCATION 'C:/data/trips';
CREATE EXTERNAL TABLE ingest.trips
LOCATION 'C:/data/trips';

-- views
CREATE VIEW recent AS
SELECT * FROM trips WHERE pickup_date >= DATE '2024-01-01';

-- drop
DROP TABLE IF EXISTS trips;
DROP VIEW IF EXISTS recent;

-- permissions
GRANT SELECT ON trips TO alice;
GRANT SELECT, INSERT ON trips TO alice;
GRANT CREATE ON SCHEMA public TO alice;
GRANT DELETE ON DATABASE analytics TO alice;

-- inspect
SHOW DATABASES;
SHOW SCHEMAS;
SHOW TABLES;
```

Rules:

- `CREATE DATABASE` without `LOCATION` uses `data/<name>`;
- a new database starts with the `public` schema;
- `CREATE EXTERNAL TABLE … STORED AS PARQUET LOCATION '<folder>'` does not copy
  data: it reads columns from the folder (`**/*.parquet`, schemas merged by
  name) and stores the path in the catalog; `STORED AS PARQUET` is optional;
- one statement per query.

## 5. Loading data (Flight)

```python
import pyarrow as pa
from mdtpdb.protocols.flight_client import MdtpFlightClient

flight = MdtpFlightClient("grpc://127.0.0.1:8815")
flight.login(user="admin", password="secret", database="analytics")

table = pa.table({
    "id": [1, 2, 3],
    "name": ["alpha", "beta", "gamma"],
    "amount": [1.5, 2.5, 3.5],
})

result = flight.put(table, "events", database="analytics", mode="append")
print(result)
```

Response:

```python
{
  "database": "analytics", "schema": "public", "table": "events",
  "location": "data/analytics/public/events",
  "file": "part-1d131c7dadcf.parquet",
  "rows": 3, "columns": 3,
  "registered": True,      # the table was registered just now
  "mode": "append",
}
```

Modes:

- `mode="append"` (default) — add a file to the table;
- `mode="overwrite"` — replace the table data (the manifest is swapped
  atomically; old files are removed by compaction after `grace_seconds`).

When the catalog has users, `put` requires an active session (`login`).
Permissions: `CREATE` on the schema for a new table, `INSERT` for an existing one.

Runnable example: [`tools/flight_demo.py`](../tools/flight_demo.py) — health,
login, Arrow upload, Arrow/pandas queries, rerun with `--mode append` or
`overwrite`:

```powershell
.\.venv\Scripts\python.exe tools\flight_demo.py --uri grpc://192.168.0.195:58815 `
    --user admin --password secret --database demo
```

## 6. Queries

```sql
SELECT * FROM events;
SELECT region, sum(amount) FROM events GROUP BY region;
SELECT e.id, c.name FROM events e JOIN customers c ON e.customer_id = c.id;

-- session temporary table
CREATE TEMP TABLE top AS SELECT * FROM events ORDER BY amount DESC LIMIT 10;
SELECT * FROM top;
```

Temporary tables are stored in the session's DuckDB file, so they survive
process suspension after idle time (see section 10).

Catalog tables are transparently replaced with parquet reads — you never need to
know file paths.

### Saving a temporary table

A query result can be made permanent:

```sql
CREATE TEMP TABLE tmp AS SELECT * FROM events WHERE amount > 100;
CREATE TABLE events_archive AS SELECT * FROM tmp;
```

Or directly `CREATE TABLE events_archive AS SELECT …` without the intermediate
temporary table. The session process writes parquet itself with DuckDB
`COPY … TO` — data never passes through the parent process; the catalog only
receives the file name. The `CREATE` privilege on the schema is required. An existing name is
`42P07`; `CREATE TABLE IF NOT EXISTS` is a no-op when the table exists;
`CREATE OR REPLACE TABLE` replaces the data. `CREATE TABLE` without
`AS SELECT` is still not supported.

Allowed: `SELECT`/`UNION`, `CREATE TEMP TABLE … AS SELECT`, dropping temporary
tables, `INSERT`/`UPDATE`/`DELETE` on temporary tables only, `SHOW`, `DESCRIBE`,
`EXPLAIN`, `SET`, `PRAGMA`.

Blocked: `ATTACH`, `COPY`, `INSTALL`, `LOAD`, direct file access
(`read_parquet`, `read_csv`, …) — bypassing the catalog is closed.

## 7. Permissions

Privileges: `SELECT`, `INSERT`, `CREATE`, `DELETE`, `ALL`.
Grant targets: a table, a schema or a database — a grant on an ancestor covers
everything inside.

- a superuser can do anything;
- if a user has no grants at all, access is open (transition mode);
- `do_put` → `INSERT`/`CREATE`; `DROP` → `DELETE`; `CREATE VIEW` → `CREATE`;
  manual compaction → superuser only.

### Default privileges

The supported command is the function `mdtpdb_alter_default_privileges`. It
defines privileges for objects that do not exist yet:

```sql
SELECT mdtpdb_alter_default_privileges(
    'GRANT', 'TABLES', 'SELECT', 'alice', 'bob', 'public');
```

| Argument | Meaning |
|---|---|
| action | `GRANT` or `REVOKE` |
| kind | `TABLES` (tables and views) or `SCHEMAS` |
| privileges | comma-separated: `'SELECT, INSERT'`, `'ALL'` |
| grantee | user name |
| owner | whose future objects; `''` — current user |
| schema | `''` — all schemas of the current database |

Every new table or view created by `bob` in `public` then gets a `SELECT` grant
for `alice`. Existing objects are not changed.

- the owner or a superuser may set another owner; otherwise `42501`;
- without a schema the template covers all schemas of the current database;
- privileges: `TABLES` — `SELECT`, `INSERT`, `DELETE`, `ALL`; `SCHEMAS` —
  `USAGE`, `CREATE`, `ALL`;
- `REVOKE` removes the template; grants already issued stay;
- templates are stored in the catalog and survive restarts.

The `ALTER DEFAULT PRIVILEGES` syntax is not supported by the PG frontend yet
(riffq/DataFusion rejects it before MDTPDB); use the function.

## 8. Views

`CREATE VIEW` stores the SQL in the catalog. At query time the view is inlined as
a subquery with its tables rewritten:

```sql
CREATE VIEW big AS SELECT id FROM events WHERE amount > 100;
SELECT * FROM big;
```

Limitation: views store no columns, so `information_schema.columns` is empty for
them; grants cannot target a view directly — grant on the schema instead.

## 9. Compaction

Loading data in small blocks creates many small files. A background worker merges
them into larger ones (`merged-*.parquet`).

```yaml
compaction:
  enabled: true
  interval_seconds: 60
  min_file_size_mb: 32      # files smaller than this are "small"
  min_files: 4              # how many are needed to start
  target_file_size_mb: 128  # output file size
  grace_seconds: 300        # when old files may be deleted
```

Run it manually:

```python
flight = MdtpFlightClient("grpc://127.0.0.1:8815")
flight.login(user="admin", password="secret")

flight.compact(database="analytics", table="events")   # one table
flight.compact(database="analytics")                  # whole database
```

A manual run works even with `enabled: false`, ignores the `min_files` threshold
(two small files are enough), but still respects `grace_seconds`. With configured
users it requires a superuser.

## 10. Session monitoring

The system schema `mdtpdb` exposes running sessions and their metrics:

```sql
SELECT session_id, user_name, database_name, schema_name, client,
       started_at, state, current_query, last_query, queries
FROM mdtpdb.sessions;

SELECT * FROM mdtpdb.session_metrics;

SELECT s.user_name, m.read_bytes, m.write_bytes
FROM mdtpdb.sessions s
JOIN mdtpdb.session_metrics m USING (session_id);
```

`mdtpdb.sessions`:

| Column | Meaning |
|---|---|
| `session_id` | session identifier |
| `user_name`, `database_name`, `schema_name` | connection context |
| `client` | client address (for PG: `ip:port`) |
| `started_at` | session start time |
| `state` | `running` (a query is executing) or `idle` |
| `current_query` | the query being executed (or NULL) |
| `last_query` | the last finished query |
| `queries` | number of queries executed |
| `memory_limit_bytes`, `threads` | effective limits of this session |
| `resource_mode` | `share`, `os` (left to the OS) or `requested` |
| `requested_memory_bytes`, `requested_threads` | limits requested by the user |
| `current_query_started_at` | when the current query started |

`mdtpdb.resources` — a single row with settings: total memory and CPUs,
`resource_shares`, share size, the `os`-mode limits, `max_sessions`,
`active_sessions`, `active_queries`.

`mdtpdb.session_metrics` holds cumulative per-process counters:
`read_bytes`, `write_bytes`, `read_ops`, `write_ops` (real OS counters:
Windows `GetProcessIoCounters`, Linux `/proc/self/io`).

Permissions: a regular user sees only their own sessions, a superuser sees all.
A long query does not block monitoring: queries from different connections are
processed in parallel.

### Suspending idle sessions

Temporary tables live in a separate DuckDB file
`<sessions.storage_dir>/<session_id>/session.duckdb`. If a session has not run
a query for longer than `sessions.idle_timeout_seconds` (900 seconds by
default, `0` disables suspension), its process is closed and its memory is
released. The next query starts a new process and reopens the file; temporary
tables are still there.

The session directory is removed when the client disconnects. Directories left
behind by a crash are removed on server start and by periodic cleanup.

### Cancelling a query

Find the running query and cancel it:

```sql
SELECT session_id, user_name, current_query
FROM mdtpdb.sessions
WHERE state = 'running';

SELECT mdtpdb_cancel('<session_id>');
```

The result contains `session_id`, `user_name`, `cancelled`. An idle session
returns `cancelled = false`; an unknown id is `42704`; another user's session
can only be cancelled by a superuser (otherwise `42501`). The cancelled
client receives `57014: canceling statement due to user request`, and the
session stays usable. Over Flight: `client.cancel('<session_id>')`.

## 11. Server state

```python
print(flight.health())
```

```python
{
  "status": "ok", "version": "0.0.1", "uptime_seconds": 125.4,
  "sessions": 1, "catalog_snapshot": 7, "databases": 2,
  "queries": 42, "errors": 1,
  "compaction": {"runs": 4, "tables_compacted": 2, "files_removed": 8,
                 "files_added": 2, "last_run": 1796367327.2},
}
```

## 12. Errors

| SQLSTATE | When |
|---|---|
| `42P01` | table/view not found |
| `42P07` | a table with this name already exists |
| `42501` | permission denied or direct file access blocked |
| `3D000` | database not found / not selected |
| `3F000` | schema not found |
| `0A000` | statement not supported |
| `42601` | syntax error |
| `53300` | session limit exceeded |
| `22023` | invalid resource request (`SET mdtpdb_*`) |
| `57P03` | catalog not ready yet |

## 13. Supported types and functions

Full reference: [sql-reference.md](sql-reference.md) — statements, catalog
commands, the type table (DuckDB → PostgreSQL → Arrow/parquet), and every
DuckDB 1.5.4 function with its restrictions
([appendix](functions-appendix.md)).

In short: DuckDB types and functions are available, but permanent tables are
read-only, file functions are blocked, and `TIME`/`INTERVAL` are lost in the
PG result.

### Complex types

| DuckDB type | PG port | Flight |
|---|---|---|
| `LIST` / `T[]` | `text[]` (1015): elements as strings; nested as JSON strings | native `list` |
| `STRUCT` | JSON text (`text`, 25) | native `struct` |
| `MAP` | JSON object as text (`text`, 25) | native `map` |
| `JSON` | `text` (25); `json_extract`/`json_type` work | `string` |

```sql
SELECT [1, 2, 3] AS arr,
       struct_pack(a := 1, b := 'x') AS st,
       map(['k'], [10]) AS mp,
       '{"a": 1}'::JSON AS doc;

SELECT arr[1], len(arr), st.a, mp['k'], json_extract(doc, '$.a') FROM ...;
```

`DESCRIBE` shows the real types (`VARCHAR[]`, `STRUCT(...)`, `MAP(...)`,
`JSON`). The PG parser rejects `{'a': 1}` and `MAP {'k': 1}` literals — use
`struct_pack()`/`map()` or load data over Flight.

## 14. Limitations

- no transactions: `BEGIN`/`COMMIT`/`ROLLBACK` are accepted but do nothing;
- permanent tables are read-only; writes go through `do_put` or temporary tables
  (`CREATE TEMP TABLE … AS SELECT`);
- after `overwrite`, old files stay until the next compaction pass;
- `DROP TABLE` on an external table (registered from someone else's folder) does
  not delete the files;
- there is no TTL, but idle sessions are suspended
  (`sessions.idle_timeout_seconds`);
- shares are not rebalanced: an idle session does not give its share back, and
  beyond the share count memory is not reserved — each session may use up to
  80% of RAM, which is left to the OS to arbitrate;
- `LOCATION` paths are not restricted to an allowed root — trust your
  configuration.
