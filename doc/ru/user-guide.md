# MDTPDB — руководство пользователя

MDTPDB (Metadata-Driven Tabular Platform, DuckDB Backend) — платформа для
аналитической работы с табличными данными: каталог метаданных в DuckDB,
данные — папки с parquet-файлами. Каталог определяет, какие таблицы есть, где
лежат их данные и кому разрешён доступ; SQL переписывается по каталогу перед
выполнением. Пользователь подключается по протоколу PostgreSQL и пишет обычный
SQL (диалект DuckDB); данные загружаются по Arrow Flight.

> **Beta до 1.0.** Проект активно развивается: API, схема каталога, поведение
> SQL и форматы на диске могут меняться без предупреждения; гарантий
> стабильности и безопасности пока нет.

Два порта:

| Порт | Протокол | Для чего |
|---|---|---|
| `pg_port` (по умолчанию 5432) | PostgreSQL wire | запросы, psql, BI-клиенты |
| `flight_port` (по умолчанию 8815) | Arrow Flight | загрузка данных, health, компактизация |

## 1. Быстрый старт

```powershell
cd <repository>
.\.venv\Scripts\python.exe -m mdtpdb.server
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
| `temp_root` | `data/tmp` | корень временных файлов сессий и воркеров |
| `host` | `0.0.0.0` | адрес обоих листенеров |
| `pg_port` | `5432` | порт PostgreSQL |
| `flight_port` | `8815` | порт Arrow Flight |
| `compaction.*` | см. раздел 9 | фоновая компактизация |
| `parquet.compression` | `snappy` | сжатие managed parquet: `snappy` / `zstd` / `none` |
| `dml.queue_size` | `10000` | максимум pending-задач permanent DML |
| `dml.insert_batch_jobs` | `64` | максимум подряд идущих INSERT в одном parquet-файле |
| `dml.insert_batch_wait_ms` | `250` | окно объединения последовательных INSERT |
| `sessions.max_sessions` | `50` | одновременных сессий |
| `sessions.max_sessions_per_user` | `0` | лимит сессий на пользователя; `0` отключает |
| `sessions.memory_per_session_mb` | `0` | явный лимит памяти сессии в МиБ (0 = авто) |
| `sessions.threads_per_session` | `0` | явное число threads на сессию (0 = авто по физическим ядрам) |
| `sessions.idle_timeout_seconds` | `900` | закрыть процесс сессии после простоя (0 = никогда) |

Переменные окружения (bootstrap и runtime-override; DML-переменные
переопределяют блок `dml` в YAML):

| Переменная | Назначение |
|---|---|
| `MDTPDB_CONFIG` | путь к YAML-конфигу |
| `MDTPDB_USER` / `MDTPDB_PASSWORD` | создать bootstrap-суперпользователя при первом старте; существующий пароль не сбрасывается |
| `MDTPDB_DB_NAME` / `MDTPDB_DB_PATH` | создать базу с заданным именем и путём |
| `MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE` | `0` по умолчанию; `1` — обязательная смена при первом входе |
| `MDTPDB_DML_QUEUE_SIZE` | максимум pending-задач permanent DML (по умолчанию `10000`) |
| `MDTPDB_DML_INSERT_BATCH_JOBS` | максимум подряд идущих INSERT в одном файле (по умолчанию `64`) |
| `MDTPDB_DML_INSERT_BATCH_WAIT_MS` | короткое окно объединения последовательных INSERT (по умолчанию `250`) |
| `MDTPDB_JSON_OID` | `1` — JSON OID 114; `0` — text OID 25 |

Аутентификация: пока в каталоге нет пользователей, вход открыт (в лог пишется
предупреждение). Как только пользователь создан, пароль требуется и на
PostgreSQL-порту, и на Flight.

Потоки сессии по умолчанию выбираются по числу доступных физических ядер:
до 4 — все доступные, 5–6 — 3, 7–16 — 4, 17–32 — 8, больше 32 — 16.
Память рассчитывается как `worker_memory × threads / physical_cores`, где
`worker_memory` — это `workers.process_memory_mb`, если он задан, иначе
`workers.cgroup_memory_mb`, иначе 80% физической RAM. Это лимит, а не
резервирование: сессии могут переподписаться. `memory_per_session_mb` и
`threads_per_session` задают лимиты вручную. Без cgroup/Job Object лимитов
система работает в небезопасном режиме; подробности — в
[справочнике конфигурации](configuration-reference.md#8-sessions).
Посмотреть план и текущую загрузку можно в `mdp.resources` и в `health`.

Запросить больше ресурсов можно командой (нужно право `CONNECT` на базу или
суперпользователь):

```sql
-- память на сессию
SET mdp_memory_limit = '2GB';
-- ядра на сессию
SET mdp_threads = 4;
-- вернуть автоматический лимит памяти
SET mdp_memory_limit = 'auto';
-- вернуть автоматические ядра
SET mdp_threads = 0;
```

Право выдаётся так: `GRANT CONNECT ON DATABASE analytics TO alice`.
Без права — ошибка `42501`. Команда возвращает действующие лимиты и режим.

## 3. Подключение

> **Тестируемые клиенты.** `psql` и JDBC/pgJDBC — обязательная часть тестовой
> матрицы; `psycopg` также покрыт протокольными тестами. DBeaver — единственный
> тестируемый GUI/SQL-интерфейс. Остальные GUI-инструменты не тестируются и
> могут работать иначе.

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

### Power BI DirectQuery (базовая совместимость)

Power BI Desktop может подключаться через встроенный PostgreSQL-коннектор в
режиме DirectQuery. Базовые сценарии проверены: настройка подключения и
обнаружение типов Npgsql, загрузка таблиц, простые агрегаты и фильтры, а также
извлечение дат (`YEAR()` отправляется как PostgreSQL `extract`). Используйте
PostgreSQL-коннектор с данными администратора базы и режим DirectQuery.

Power BI не разрешает часть DAX-выражений, например `FORMAT`, в вычисляемых
столбцах DirectQuery; это ограничение самого Power BI. Используйте части даты
(`YEAR`, `MONTH`, `QUARTER`) или native SQL с `date_trunc`/`EXTRACT`.
Углублённые сценарии DirectQuery, связи и time intelligence пока не входят в
базовую проверку совместимости. Для ручного DAX-харнесса к локальному SSAS,
который запускает Power BI Desktop, см.
[`testing/powerbi/README.md`](../../testing/powerbi/README.md) и отчёт
[`doc/ru/powerbi-dax-coverage.md`](powerbi-dax-coverage.md).

### Большие таблицы в DBeaver

При открытии таблицы data editor выполняет обычный
`SELECT ... FROM table` и просит драйвер отдать страницу. В PostgreSQL/JDBC
`fetchSize` использует серверный portal только при **выключенном
auto-commit**. По умолчанию DBeaver включает auto-commit: драйвер не
передаёт лимит строк, и сервер отдаёт всю таблицу.

Перед открытием большой таблицы:

1. выключите **Auto-commit** на панели DBeaver (или в настройках соединения);
2. установите **Fetch size** равным `200`.

Сервер теперь отдаёт Arrow-батчи лениво, поэтому первая страница portal не
материализует весь результат. Как запасной вариант — открыть таблицу через
SQL editor с явным лимитом:

```sql
SELECT * FROM fhv.trips LIMIT 200;
```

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
from mdtpdb_client import MdtpFlightClient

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

Готовый пример: [`testing/flight_demo.py`](../../testing/flight_demo.py) — health,
login, загрузка Arrow-таблицы, запросы в Arrow/pandas, повторный запуск с
`--mode append`/`overwrite`. Для pandas-вывода нужен extra examples
(`pip install -e ".[examples]"` или `pip install "mdtpdb-client[pandas]"` для
отдельного клиента):

```powershell
.\.venv\Scripts\python.exe testing\flight_demo.py --uri grpc://localhost:58815 `
    --user admin --password secret --database demo
```

### Импорт базы DuckDB

Отдельный файл DuckDB можно скопировать в новую базу MDTPDB без Flight-клиента:

```sql
SELECT mdp_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

Файл должен быть доступен процессу сервера, а вызывающий пользователь должен
быть суперпользователем. Все обычные таблицы из пользовательских схем
экспортируются в parquet; схема DuckDB `main` становится схемой MDTPDB
`public`. View, индексы, ограничения и последовательности не копируются.
Строка результата содержит `database`, `schemas`, `tables`, `rows`,
`views_skipped` и `location`.

Существующие имена баз не перезаписываются. Полная процедура, пример с
официальной TPC-H и замечания по безопасности — в
[загрузка данных](data-loading.md#импорт-базы-duckdb).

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
создаёт пустую managed-таблицу, чтобы DBeaver мог создать target перед DML.

Разрешено: `SELECT`/`UNION`, `CREATE TEMP TABLE … AS SELECT`, `DROP` временных
таблиц, `INSERT`/`UPDATE`/`DELETE` по временным, очередь permanent DML,
`SHOW`, `DESCRIBE`, `EXPLAIN`, `SET`, `PRAGMA`.

### Два вида DML: TEMP и permanent

`INSERT` — это не одна функция. В MDTPDB есть два разных DML-пути:

| | `CREATE TEMP TABLE` + DML | `CREATE TABLE` + DML |
|---|---|---|
| Выполнение | native DuckDB в сессии | асинхронная очередь родителя |
| Синтаксис | полный DuckDB DML | базовые `INSERT VALUES/SELECT`, `UPDATE`, `DELETE` |
| `RETURNING` / `ON CONFLICT` | да | нет, `0A000` |
| Результат | обычный результат DuckDB | `queued` + `operation_id` |
| `WAIT` | нет | да |
| WAL / `mdp.dml_queue` | нет | да |
| После disconnect | исчезает | остаётся |
| Права | нет, таблица локальна | права на таблицу |

**TEMP-таблица — native DuckDB DML:**

```sql
CREATE TEMP TABLE tmp_candles (
    dt DATE PRIMARY KEY,
    open DOUBLE,
    close DOUBLE
);
INSERT INTO tmp_candles
SELECT dt, open, close FROM market.candles
WHERE dt >= DATE '2026-01-01';

INSERT INTO tmp_candles VALUES (DATE '2026-01-02', 100.0, 101.0)
ON CONFLICT (dt) DO UPDATE SET close = excluded.close;

UPDATE tmp_candles SET close = close + 1 WHERE dt = DATE '2026-01-02';
DELETE FROM tmp_candles WHERE close < 0;
```

Это обычный DuckDB: `RETURNING`, `ON CONFLICT`, касты и другой native-синтаксис
работают. Очереди и `WAIT` здесь нет — запрос выполняется синхронно.
TEMP-таблицы живут в DuckDB-файле сессии и исчезают при disconnect.

**Permanent-таблица — очередь MDTPDB:**

```sql
CREATE TABLE market.candles (
    dt DATE, open DOUBLE, close DOUBLE
);

INSERT INTO market.candles VALUES (DATE '2026-01-02', 100.0, 101.0);
UPDATE market.candles SET close = 102.0 WHERE dt = DATE '2026-01-02' WAIT 30;
DELETE FROM market.candles WHERE close < 0 WAIT 30;
```

Permanent DML возвращает `queued`; запись делается позже в родительском
процессе. Если следующему запросу нужны эти данные — используйте `WAIT` или
опрашивайте `mdp.dml_queue` (только superuser).

**Разрешение имён:** TEMP-таблица с тем же неквалифицированным именем перекрывает
таблицу каталога на всю сессию: `SELECT`, DML и `DROP TABLE` работают с
TEMP-таблицей. Для постоянной таблицы при существующей TEMP используйте имя со
схемой (`public.events`). Квалифицированный DML идёт через permanent-очередь,
DML по неквалифицированному имени остаётся native в сессии.

### Permanent `INSERT` / `UPDATE` / `DELETE`

> **DML для загрузки — только с батчевыми INSERT.** Объединяйте сотни–тысячи
> строк в один `INSERT ... VALUES (...), (...)` или `INSERT ... SELECT`.
> Построчный INSERT — только совместимость: он создаёт много мелких parquet
> и работает медленно. Штатный bulk-путь — Arrow Flight `do_put`.

Постоянный DML ставится в очередь и выполняется одним writer’ом родительского
процесса. Это совместимость с инструментами (DBeaver, загрузчики с одиночными
строками); для больших загрузок используйте Arrow Flight `do_put`. Клиент
сразу получает `queued` и `operation_id`, а прогресс виден в `mdp.dml_queue`
(только superuser):

```sql
INSERT INTO public.events VALUES (1, 'a');
UPDATE public.events SET value = 'b' WHERE id = 1 WAIT 30;
DELETE FROM public.events WHERE id = 1 WAIT 30;
```

Поддерживаются только базовые `INSERT VALUES/SELECT`, `UPDATE`, `DELETE`.
`RETURNING` и `ON CONFLICT` возвращают `0A000`. `UPDATE`/`DELETE` переписывают только затронутые parquet-файлы через
`.dml-staging/<operation_id>/` и один раз меняют manifest; это по-прежнему
операции очереди, а не транзакции.
Подряд идущие `INSERT` к одной таблице пишутся одним parquet-файлом. Очередь
пишет принятые задачи в `data/dml.wal` бинарными записями v2 с CRC32 и
fsync до ответа `queued`; pending-задачи восстанавливаются после падения.
`dml.group_fsync: true` объединяет fsync нескольких enqueue в один барьер
(по умолчанию выключен), с границами `group_fsync_window_ms` (5 мс),
`group_fsync_max_records` (256), `group_fsync_max_bytes` (8 МиБ). Dispatcher ограничен
`dml.queue_size` / `MDTPDB_DML_QUEUE_SIZE` (по умолчанию 10000), а batch INSERT —
`dml.insert_batch_jobs` / `MDTPDB_DML_INSERT_BATCH_JOBS` (по умолчанию 64) и
коротким окном `dml.insert_batch_wait_ms` /
`MDTPDB_DML_INSERT_BATCH_WAIT_MS` (по умолчанию 250 мс); при переполнении
отправители ждут. Разные таблицы обрабатываются параллельно per-table
worker’ами; `dml.max_parallel_workers` / `MDTPDB_DML_MAX_PARALLEL_WORKERS`
ограничивает их число (по умолчанию 4). Для одной таблицы всегда один worker,
поэтому порядок её задач сохраняется. `WAIT` ждёт завершения своей задачи,
а не последующие.
Изоляции и отката по-прежнему нет.

Быстрый сброс и detach:

```sql
TRUNCATE TABLE public.events;
DETACH TABLE public.events TO '/app/data/archive/events';
```

`TRUNCATE` заменяет manifest одним пустым parquet-файлом без scan строк;
старые файлы остаются для compaction. Нужен `DELETE`.

`DETACH` доступен только superuser: удаляет запись каталога и переносит всю
папку таблицы в absolute target. Target должен быть вне папок всех баз и ещё
не существовать. Перед detach остановите DML и читателей.

Перенос объектов между схемами:

```sql
ALTER TABLE public.events SET SCHEMA archive;
ALTER VIEW public.report SET SCHEMA archive;
```

Переносить объект может только владелец или superuser; нужен `CREATE` на
целевой схеме. Папка managed-таблицы переносится вместе с объектом;
external/S3-данные остаются по текущему пути. Ссылки view перепривязываются
к старой схеме, а зависимые view обновляются при переносе таблицы. Исходная и
целевая схемы должны быть в одной базе.

Запрещено: `ATTACH`, `COPY`, `INSTALL`, `LOAD`, прямое чтение файлов
(`read_parquet`, `read_csv`, …) — обход каталога закрыт.

### Обходной путь для «сырого» SQL

Некоторые конструкции DuckDB отклоняются PG-фронтендом до того, как их увидит
MDTPDB. Главный пример — `ASOF JOIN`: DataFusion ожидает `MATCH_CONDITION`, а
DuckDB использует `ON`. Такой запрос можно выполнить в сессии через
`mdp_query`:

```sql
SELECT * FROM mdp_query('
    SELECT t.symbol, t.ts, q.price
    FROM trades t
    ASOF JOIN quotes q
      ON t.symbol = q.symbol AND t.ts >= q.ts
    ORDER BY t.symbol, t.ts
');
```

DataFusion разбирает только внешний `SELECT mdp_query(...)`. Внутренний SQL
исполняется в сессии и по-прежнему проходит обычное переписывание, разрешение
таблиц каталога, проверку прав и запрещённых функций. Одинарные кавычки внутри
строки удваиваются (`''`). Prepared statements поддерживаются.

`mdp_query` предназначен для read-запросов, которые не может разобрать
фронтенд; это не способ обойти права или запрет файловых функций.

## 7. Права

Права: `SELECT`, `INSERT`, `UPDATE`, `CREATE`, `DELETE`, `ALL`.
Объект гранта: таблица, схема или база — грант на предка действует на всё
вложенное.

- суперпользователь может всё;
- если пользователю не выдан ни один грант, доступ открыт (переходный режим);
- `do_put` → `INSERT`/`CREATE`; очередь permanent DML → `INSERT`/`UPDATE`/`DELETE`;
  `DROP` → `DELETE`; `CREATE VIEW` → `CREATE`; ручная компактизация → суперпользователь.

### Права по умолчанию

Штатная команда — функция `mdp_alter_default_privileges`. Она задаёт
права для объектов, которые появятся позже:

```sql
SELECT mdp_alter_default_privileges(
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
- права: для `TABLES` — `SELECT`, `INSERT`, `UPDATE`, `DELETE`, `ALL`; для `SCHEMAS` —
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
  max_run_seconds: 120      # soft-бюджет на запуск; 0 = без лимита
  max_batch_seconds: 30     # жёсткий лимит на merge; 0 = без прерывания
  defer_if_dml_pending: true # не запускать background compaction при pending DML
```

Ручной запуск:

```python
flight = MdtpFlightClient("grpc://127.0.0.1:8815")
flight.login(user="admin", password="secret")

flight.compact(database="analytics", table="events")   # одна таблица
flight.compact(database="analytics")                  # вся база
```

Ручной запуск работает и при `enabled: false`, игнорирует порог `min_files`
(достаточно двух мелких файлов), но уважает `grace_seconds` и бюджеты времени.
При настроенных пользователях требует суперпользователя. По истечении времени
завершённые батчи коммитятся, незавершённые таблицы ждут следующего запуска.

## 10. Мониторинг сессий

Служебная схема `mdtpdb` показывает запущенные сессии и их метрики:

```sql
SELECT session_id, user_name, database_name, schema_name, client,
       started_at, state, current_query, last_query, queries
FROM mdp.sessions;

SELECT * FROM mdp.session_metrics;

SELECT s.user_name, m.read_bytes, m.write_bytes
FROM mdp.sessions s
JOIN mdp.session_metrics m USING (session_id);
```

`mdp.sessions`:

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
| `resource_mode` | `auto` (автоматический расчёт) или `requested` (явный `SET`) |
| `requested_memory_bytes`, `requested_threads` | запрошенные пользователем лимиты |
| `current_query_started_at` | когда начался текущий запрос |

`mdp.resources` — одна строка с планом: всего памяти и логических/физических
ядер, доступные CPU, бюджет и источник памяти воркеров, `threads_per_session`,
`memory_per_session_bytes`, источник лимитов (`auto`/`manual`), `max_sessions`,
`max_sessions_per_user`, `active_sessions`, `active_queries`.

`mdp.session_metrics` — накопительные счётчики процесса сессии:
`read_bytes`, `write_bytes`, `read_ops`, `write_ops` (реальные счётчики ОС:
Windows `GetProcessIoCounters`, Linux `/proc/self/io`).

`mdp.active_queries` содержит `host` (hostname сервера), `client_ip` (IP
клиента, если известен) и legacy-поле `client` (адрес/метка worker). Поле
`progress_percent` показывает оценку прогресса DuckDB (0–100); `NULL`, если
запрос слишком короткий или оператор не умеет отдавать прогресс. Прогресс
обновляется примерно раз в 100 мс.

`waiting_for_client` равен true, пока worker сессии заблокирован в ожидании
свободного result-slot; `waiting_for_client_seconds` показывает длительность
ожидания. Большое значение вместе с застывшим `progress_percent` обычно
означает suspended portal/result stream («зомби»-запрос), который клиент не
вычитывает. Найти его можно так:

```sql
SELECT session_id, user_name, query, duration_seconds,
       progress_percent, waiting_for_client_seconds
FROM mdp.active_queries
WHERE waiting_for_client
ORDER BY waiting_for_client_seconds DESC;
```

Права: обычный пользователь видит только свои сессии, суперпользователь — все.
Долгий запрос не блокирует мониторинг: запросы разных подключений
обрабатываются параллельно.

### Приостановка простаивающих сессий

Временные таблицы сессии хранятся в отдельном DuckDB-файле
`<temp_root>/sessions/<session_id>/session.duckdb`. Если сессия не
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
FROM mdp.sessions
WHERE state = 'running';

SELECT mdp_cancel('<session_id>');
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
  "status": "ok", "version": "<server-version>", "uptime_seconds": 125.4,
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
| `22023` | некорректный запрос ресурсов (`SET mdp_*`) |
| `57P03` | каталог ещё не готов (сессия стартовала раньше снапшота) |

## 13. Поддерживаемые типы и функции

Полный справочник: [sql-reference.md](sql-reference.md) — операторы, команды
каталога, таблица типов (DuckDB → PostgreSQL → Arrow/parquet) и все функции
DuckDB 2.0.1 с ограничениями ([документация функций DuckDB 2.0](https://duckdb.org/docs/2.0/sql/functions/overview)).

Коротко: все встроенные типы DuckDB 2.0.1 покрыты
[контрактом системы типов](type-system.md), включая расширенные `HUGEINT`,
`UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`, `TIMETZ`,
`TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS`/`TIMESTAMPTZ_NS`, `INTERVAL`, `BIT`, `UNION`,
`GEOMETRY` и `VARIANT`; постоянные таблицы принимают очередь DML, но массовую
загрузку лучше делать через Arrow Flight. Файловые функции заблокированы.
С пропатченным riffq
`TIME`/`INTERVAL` возвращаются как нормальные PostgreSQL-типы; `TIMETZ`
использует PostgreSQL `timetz` и сохраняет offset для выражений, view и managed CTAS-таблиц.
Старые parquet-таблицы до roundtrip-фикса могут содержать UTC; конвертация может замедлять запросы,
см. [совместимость типов](type-compatibility.md#сохранение-offset-у-timetz).
| `UUID` | UUID OID **2950** | `string` |
| `HUGEINT` | `numeric` OID **1700** | `decimal128(38,0)` |
| `UHUGEINT` | `mdp.uint16` (OID 1900000011), text | `string` + `mdtpdb.uint16` |
| `BIGNUM` / `VARINT` | `mdp.bignum` (OID 1900000017), text | `string` + `mdtpdb.bignum` |
| `TIME_NS` | `mdp.time_ns` (OID 1900000013), text | `time64[ns]` |
| `TIMETZ` | `timetz` OID **1266** | `string` + `mdtpdb.timetz` |
| `TIMESTAMP_S` / `TIMESTAMP_MS` | `timestamp` OID **1114** | native timestamp unit |
| `TIMESTAMP_NS` | `mdp.timestamp_ns` (OID 1900000015), text | `timestamp[ns]` |
| `TIMESTAMPTZ_NS` | `mdp.timestamptz_ns` (OID 1900000025), text | `timestamp[ns, tz]` |
| `INTERVAL` | `interval` OID **1186** | `month_day_nano_interval` |
| `BIT` | `varbit` OID **1562** | `string` + `mdtpdb.bit` |
| `UNION(...)` | `mdp.union` (OID 1900000019), text JSON | native sparse union |
| `GEOMETRY` | `mdp.geometry` (OID 1900000021), text WKT | `geoarrow.wkb` |
| `VARIANT` | `mdp.variant` (OID 1900000023), text JSON | `string` + `mdtpdb.variant` |
| `STRUCT` | JSON OID **114**; psycopg декодирует в `dict` | нативный `struct` |

`mdp.union` и `mdp.geometry` — обобщённые типы отображения; для исполняемого
DDL, сохраняющего нативную сигнатуру union и тип геометрии, используйте
`mdp_get_ddl()`. Расширенным типам нужен SQL `CREATE TABLE` перед
Flight-загрузкой. Массивы расширенных скалярных типов сохраняют нативный тип
DuckDB в SQL и `mdp_get_ddl()`, но клиенты получают их текстовыми массивами
(`text[]` / `list<string>`). См. [контракт системы типов](type-system.md) и
[поведение типов в клиентах](clients/README.md).
| `MAP` | JSON OID **114**; psycopg декодирует в `dict` | нативный `map` |
| `STRUCT[]` / `MAP[]` | `json[]` OID **199**; список JSON-значений | нативные списки `struct`/`map` |
| `JSON` | JSON OID **114**; psycopg декодирует в `dict` | `string` + extension metadata |

```sql
SELECT [1, 2, 3] AS arr,
       struct_pack(a := 1, b := 'x') AS st,
       map(['k'], [10]) AS mp,
       '{"a": 1}'::JSON AS doc;

SELECT arr[1], len(arr), st.a, mp['k'], json_extract(doc, '$.a') FROM ...;
```

`DESCRIBE` показывает реальные типы (`VARCHAR[]`, `STRUCT(...)`,
`MAP(...)`, `JSON`). SQL через PostgreSQL-клиент принимает и компактные
литералы (`{'a': 1}`, `MAP {'k': 1}`), и `struct_pack()`/`map()`; через Flight
загружаются нативные типы.

Управляемые `CREATE TABLE ... JSON` и CTAS сохраняют логический тип JSON в
каталоге и Parquet; SQL INSERT/UPDATE проверяют значения как JSON. Для Flight
`do_put` новая таблица получает JSON только при Arrow-расширении
`arrow.json` (`pa.json_()` или `ARROW:extension:name = arrow.json`);
обычная Arrow-строка создаёт `VARCHAR`. При дозаписи обычных JSON-строк в уже
существующую JSON-колонку сервер приводит и проверяет их по целевому типу.

Колонки `LIST`/`T[]` возвращаются через PostgreSQL как типизированные массивы:
`boolean[]` 1000, `smallint[]` 1005, `integer[]` 1007, `text[]` 1009,
`bigint[]` 1016, `real[]` 1021, `double precision[]` 1022, `numeric[]` 1231,
`timestamp[]` 1115, `date[]` 1182, `time[]` 1183, `timestamptz[]` 1185,
`uuid[]` 2951 и `json[]` 199. PostgreSQL получает исходный тип элементов, а не
превращённый в строки `text[]`. Вложенные списки используют array OID базового
элемента и многомерный литерал PostgreSQL. Managed-колонки `UUID[]`/`JSON[]`
проверяют значения при SQL DML и Flight ingest и сохраняют логический тип в
каталоге.

Строковый тип у нас один — неограниченный UTF-8 `VARCHAR`. `VARCHAR(n)`,
`CHAR`, `BPCHAR` и `NCHAR` отклоняются, а не молча игнорируют длину/padding;
для неограниченных строк используйте `VARCHAR`/`TEXT`/`STRING`. `VARCHAR`
мапится в PostgreSQL `text` (25) и `text[]` (1009).

## 14. Ограничения

- нет транзакций: `BEGIN`/`COMMIT`/`ROLLBACK` принимаются, но ничего не делают;
- постоянные таблицы принимают очередь DML (базовые INSERT/UPDATE/DELETE);
  массовую запись по-прежнему лучше делать через `do_put`;
- после `overwrite` старые файлы лежат до ближайшего прохода компактизации;
- `DROP TABLE` внешней таблицы (зарегистрированной из чужой папки) не удаляет
  файлы;
- TTL нет, но простаивающие сессии приостанавливаются
  (`sessions.idle_timeout_seconds`);
- лимиты памяти не резервируются и не перераспределяются: сессии конкурируют
  first-come-first-served и могут переподписаться. Без cgroup/Job Object
  лимитов сервер работает в небезопасном режиме, и за переподписку отвечает
  ОС (возможен OOM);
- пути `LOCATION` не ограничены разрешённым корнем — доверяйте конфигурации.
