# MDTPDB — руководство пользователя

English version: [../user-guide.md](../user-guide.md).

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
-- память на сессию
SET mdtpdb_memory_limit = '2GB';
-- ядра на сессию
SET mdtpdb_threads = 4;
-- вернуть автоматическую долю
SET mdtpdb_memory_limit = 'auto';
-- вернуть автоматические ядра
SET mdtpdb_threads = 0;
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
-- папка data/analytics
CREATE DATABASE analytics;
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

Готовый пример: [`tools/flight_demo.py`](../../tools/flight_demo.py) — health,
login, загрузка Arrow-таблицы, запросы в Arrow/pandas, повторный запуск с
`--mode append`/`overwrite`:

```powershell
.\.venv\Scripts\python.exe tools\flight_demo.py --uri grpc://192.168.0.195:58815 `
    --user admin --password secret --database demo
```

### Импорт базы DuckDB

Отдельный файл DuckDB можно скопировать в новую базу MDTPDB без Flight-клиента:

```sql
SELECT mdtpdb_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

Файл должен быть доступен процессу сервера, а вызывающий пользователь должен
быть суперпользователем. Все обычные таблицы из пользовательских схем
экспортируются в parquet; схема DuckDB `main` становится схемой MDTPDB
`public`. View, индексы, ограничения и последовательности не копируются.
Строка результата содержит `database`, `schemas`, `tables`, `rows`,
`views_skipped` и `location`.

Существующие имена баз не перезаписываются. Полная процедура, пример с
официальной TPC-H и замечания по безопасности — в
[Импорт базы DuckDB](import-duckdb.md).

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

### Обходной путь для «сырого» SQL

Некоторые конструкции DuckDB отклоняются PG-фронтендом до того, как их увидит
MDTPDB. Главный пример — `ASOF JOIN`: DataFusion ожидает `MATCH_CONDITION`, а
DuckDB использует `ON`. Такой запрос можно выполнить в сессии через
`mdtpdb_query`:

```sql
SELECT * FROM mdtpdb_query('
    SELECT t.symbol, t.ts, q.price
    FROM trades t
    ASOF JOIN quotes q
      ON t.symbol = q.symbol AND t.ts >= q.ts
    ORDER BY t.symbol, t.ts
');
```

DataFusion разбирает только внешний `SELECT mdtpdb_query(...)`. Внутренний SQL
исполняется в сессии и по-прежнему проходит обычное переписывание, разрешение
таблиц каталога, проверку прав и запрещённых функций. Одинарные кавычки внутри
строки удваиваются (`''`). Prepared statements поддерживаются.

`mdtpdb_query` предназначен для read-запросов, которые не может разобрать
фронтенд; это не способ обойти права или запрет файловых функций.

## 7. Права

Права: `SELECT`, `INSERT`, `CREATE`, `DELETE`, `ALL`.
Объект гранта: таблица, схема или база — грант на предка действует на всё
вложенное.

- суперпользователь может всё;
- если пользователю не выдан ни один грант, доступ открыт (переходный режим);
- `do_put` → `INSERT`/`CREATE`; `DROP` → `DELETE`; `CREATE VIEW` → `CREATE`;
  ручная компактизация → суперпользователь.

### Роли

Роли без входа группируют права. Суперпользователь создаёт роли и назначает их:

```sql
CREATE ROLE analysts;
GRANT analysts TO alice;
GRANT SELECT ON TABLE demo.public.sales TO analysts;
```

Участник наследует все права всех назначенных ролей. Отзыв:
`REVOKE analysts FROM alice`; `DROP ROLE analysts` удаляет роль, её членства и
гранты. Подробнее — [Роли](roles.md).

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
  "status": "ok", "version": "0.1.10", "uptime_seconds": 125.4,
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
