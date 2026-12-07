# MDTPDB — поддерживаемые типы и функции (SQL reference)

Metadata-Driven Tabular Platform, DuckDB Backend.

> Снимок: 2026-12-04 · ветка `main`, версия `0.0.5` · DuckDB **1.5.4** ·
> Python 3.12.10 · Windows.
>
> Документ отвечает на вопрос «что из SQL реально работает в MDTPDB».
> Речь не о «чистом» DuckDB: между клиентом и движком стоит слой
> переписывания, который меняет и набор допустимых операторов, и то, как
> типы доезжают до клиента.

Связанные документы:

- [руководство пользователя](user-guide.md) — подключение, команды каталога,
  загрузка данных, права;
- [архитектура](arch.md) — как устроены сессии, каталог и переписывание SQL;
- [приложение: все функции DuckDB 1.5.4](functions-appendix.md) — полный
  список из `duckdb_functions()` с пометками.

---

## 1. Введение

MDTPDB — аналитическая СУБД: метаданные лежат в DuckDB-каталоге
(`data/system.db`), данные — в папках parquet. **Своего SQL-движка и своего
диалекта у MDTPDB нет**: SQL исполняет DuckDB 1.5.4 внутри процесса сессии
(версия зафиксирована в `pyproject.toml`). Поэтому доступны типы и функции
DuckDB 1.5.4 — но с ограничениями, которые добавляет обвязка.

### 1.1. Путь запроса

```
psql / psycopg / BI-клиент
   │  PostgreSQL wire
   ▼
riffq (src/mdtpdb/protocols/pg_server.py)
   ├── команды каталога ──► родительский процесс: каталог DuckDB
   │                        (CREATE DATABASE, GRANT, SHOW TABLES, …)
   │  Arrow Flight
   ▼
процесс сессии (свой DuckDB 1.5.4, база `:memory:`)
   │  sqlglot: разбор → замена таблиц каталога на read_parquet('<папка>')
   │           → генерация SQL обратно
   ▼
DuckDB 1.5.4 ──► Arrow (`to_arrow_reader`) ──► riffq ──► PostgreSQL wire
```

Что из этого следует:

1. **Имена таблиц каталога — виртуальные.** `orders` в запросе до исполнения
   заменяется на `read_parquet('C:/data/.../orders')`; путь и список файлов
   берутся из каталога. Пользователю не нужно (и нельзя) знать путь.
2. **Два разных источника типов.** Колонки каталога в `pg_catalog`/`information_schema`
   описываются словарём `_PG_TYPE_OIDS` из `pg_server.py`, а колонки
   результата запроса riffq выводит из Arrow-схемы. Эти отображения
   не совпадают (см. раздел 3).
3. **Каталог команд и транзакций — только на PG-порту.** Прямой вызов
   Flight (`get_flight_info`) отправляет SQL в тот же rewrite, но без
   каталог-команд, без no-op транзакций и без системных вьюх `mdtpdb.*`.

### 1.2. Ограничения — коротко

| № | Ограничение | Подробнее |
|---|---|---|
| 1 | Один оператор на запрос, скрипты и `;`-цепочки не поддерживаются | 2.2 |
| 2 | Создавать можно только **временные** таблицы; постоянные — через каталог и Flight | 2.2, 5.1 |
| 3 | Прямое чтение файлов (`read_parquet`, `read_csv`, …) заблокировано | 4.3 |
| 4 | `ATTACH`, `COPY`, `INSTALL`, `LOAD` запрещены | 2.2 |
| 5 | Транзакций нет: `BEGIN`/`COMMIT`/`ROLLBACK` на PG-порту — no-op | 5.1 |
| 6 | `SET search_path` не влияет на выбор схемы каталога | 5.1 |
| 7 | Запрос пересобирается sqlglot: часть синтаксиса теряется (`EXPLAIN`, `TABLESAMPLE`) | 2.4 |
| 8 | `TIME`/`INTERVAL` теряются на пути Arrow → PostgreSQL; `STRUCT`/`MAP` отдаются JSON-текстом, `LIST` — `text[]` | 3.4 |
| 9 | Пользовательские функции и макросы создать нельзя | 4.5 |

### 1.3. Термины

| Термин | Значение |
|---|---|
| Каталог | Метаданные MDTPDB: базы, схемы, таблицы, колонки, вьюхи, права |
| Таблица каталога | Постоянная таблица: папка parquet + запись в каталоге |
| Временная таблица | Таблица в DuckDB-файле сессии; в каталог не попадает, переживает приостановку процесса |
| Rewrite | `src/mdtpdb/sql/rewrite.py`: разбор SQL, подмена таблиц, проверка прав |
| Сессия | Процесс с собственным DuckDB-файлом; может приостанавливаться и переоткрываться |

---

## 2. Поддерживаемые операторы

Проверка идёт в два шага. Сначала `parse_command`
(`src/mdtpdb/catalog/commands.py`) ищет команду каталога — если нашёл,
исполняет её родительский процесс. Иначе `rewrite_sql` сверяет тип узла
sqlglot с белым списком (`SELECT`, `UNION`, `SHOW`, `DESCRIBE`, `EXPLAIN`,
`SET`, `PRAGMA`, `CREATE`, `DROP`, `INSERT`, `UPDATE`, `DELETE`) и отдельно
разбирает `CREATE`/`DROP`/DML. Всё остальное отклоняется с SQLSTATE `0A000`.

### 2.1. Разрешённые операторы

| Оператор | Пример | Поведение и ограничения |
|---|---|---|
| `SELECT` | `SELECT region, sum(amount) FROM events GROUP BY region` | Полный SELECT DuckDB: `WHERE`, `GROUP BY`, `HAVING`, `QUALIFY`, `WINDOW`, `ORDER BY`, `LIMIT/OFFSET`, JOIN, подзапросы, `PIVOT`/`UNPIVOT`, `FROM t` без `SELECT`. Таблицы каталога переписываются |
| `UNION` / `INTERSECT` / `EXCEPT` | `SELECT 1 UNION ALL SELECT 2` | Верхнеуровневый `UNION` разрешён; ветви переписываются как обычно |
| Подзапрос в `FROM`, `VALUES` | `SELECT * FROM (VALUES (1),(2)) v(x)` | Работает |
| `WITH` (CTE) | `WITH x AS (SELECT 1) SELECT * FROM x` | Поддерживается; имена CTE учитывают SQL scope и перекрывают таблицы каталога — см. 2.1.1 |
| `CREATE TEMP TABLE … AS SELECT` | `CREATE TEMP TABLE top AS SELECT * FROM events` | Источники переписываются, цель — нет. Допустим и `CREATE TEMP TABLE t (a INT)` |
| `CREATE [OR REPLACE] TABLE … AS SELECT` | `CREATE TABLE archive AS SELECT * FROM temp_table` | Сессия пишет parquet через `COPY`, родитель регистрирует таблицу; нужен `CREATE` на схему. `IF NOT EXISTS` — no-op, `OR REPLACE` — замена, повтор имени — `42P07` |
| `INSERT` | `INSERT INTO top SELECT * FROM events` | Только во временную таблицу |
| `UPDATE` | `UPDATE top SET amount = 0 WHERE …` | Только временная таблица |
| `DELETE` | `DELETE FROM top WHERE …` | Только временная таблица |
| `DESCRIBE` | `DESCRIBE orders`, `DESCRIBE SELECT 1` | Цель переписывается, поэтому схема таблицы каталога видна |
| `SET` | `SET threads = 2`, `SET mdtpdb_memory_limit = '2GB'` | Применяется к DuckDB сессии; `SET mdtpdb_*` обрабатывает сервер (5.1) |
| `PRAGMA` | `PRAGMA version` | Только про DuckDB-сессию, не про каталог MDTPDB (5.1) |
| `SHOW DATABASES` / `SHOW SCHEMAS` / `SHOW TABLES` | `SHOW TABLES` | Команды каталога, см. 2.3 |
| `CREATE ROLE <name>` | `CREATE ROLE analysts` | Только суперпользователь; роль без входа |
| `DROP ROLE [IF EXISTS] <name>` | `DROP ROLE analysts` | Только суперпользователь; удаляет членства и гранты |
| `GRANT <role> TO <user>` | `GRANT analysts TO alice` | Только суперпользователь; членство в роли |
| `REVOKE <role> FROM <user>` | `REVOKE analysts FROM alice` | Только суперпользователь; членство в роли |
| `SELECT mdtpdb_alter_default_privileges(…)` | `SELECT mdtpdb_alter_default_privileges('GRANT','TABLES','SELECT','alice')` | Штатная команда прав по умолчанию, см. 2.3.1 |
| `SELECT mdtpdb_import_duckdb('<путь>'[, '<база>'])` | `SELECT mdtpdb_import_duckdb('/imports/tpch-sf1.db', 'tpch')` | Только суперпользователь; импортирует таблицы DuckDB в новую parquet-базу; см. [загрузка данных](data-loading.md#импорт-базы-duckdb) |
| `SELECT mdtpdb_query('<sql>')` | `SELECT * FROM mdtpdb_query('SELECT … ASOF JOIN …')` | Исполняет внутренний SQL в сессии в обход DataFusion; rewrite и права всё равно применяются, см. 2.3.2 |
| Команды каталога | `CREATE DATABASE`, `GRANT`, … | См. 2.3 |

### 2.1.1. Разрешение имён CTE

Имена CTE разрешаются с учётом SQL scope. CTE перекрывает таблицу каталога
только там, где он виден; ссылки вне этого scope по-прежнему идут в каталог.

```sql
-- orders — это CTE, а не таблица каталога
WITH orders AS (SELECT * FROM archived_orders)
SELECT * FROM orders;

-- тело CTE всё равно переписывает свой физический источник
WITH recent AS (SELECT * FROM orders WHERE amount > 100)
SELECT * FROM recent;
```

Покрытые случаи:

- **Вложенные CTE**: внутренний `WITH orders AS (...)` перекрывает внешний CTE
  с тем же именем только внутри своего подзапроса.
- **Recursive CTE**: `WITH RECURSIVE t AS (... FROM t ...)` не разрешает
  self-reference как таблицу каталога.
- **Одинаковые имена в разных scope**: каждый подзапрос разрешает свой CTE.
- **CTE с именем физической таблицы**: внутри scope побеждает CTE; одноимённая
  физическая таблица снаружи по-прежнему читается из каталога.
- **Correlated subqueries**: унаследованные имена CTE распознаются в
  подзапросе; физические таблицы переписываются как обычно.

### 2.1.2. Диагностические функции

Эти скалярные функции описывают текущее подключение/сессию и сервер. Работают
как обычные выражения `SELECT` и поддерживаются prepared statements.

| Функция | Результат |
|---|---|
| `mdtpdb_version()` | версия MDTPDB |
| `mdtpdb_session_id()` | UUID текущей Flight-сессии; создаёт её при первом вызове |
| `mdtpdb_current_user()` | аутентифицированный пользователь PostgreSQL |
| `mdtpdb_current_database()` | выбранная база или default из конфига |
| `mdtpdb_current_schema()` | текущая схема (`public`) |
| `mdtpdb_uptime_seconds()` | uptime сервера в секундах |
| `mdtpdb_catalog_version()` | версия снимка каталога |
| `mdtpdb_is_superuser()` | является ли пользователь суперпользователем |

```sql
SELECT mdtpdb_version();
SELECT mdtpdb_session_id();
SELECT mdtpdb_current_user();

SELECT mdtpdb_version() AS version;
```

Значения привязаны к подключению/сессии: два клиента обычно получают разные
`mdtpdb_session_id()`.

### 2.2. Запрещённые операторы

| Оператор | Ошибка | Комментарий |
|---|---|---|
| `ATTACH` / `DETACH` | `0A000: statement is not supported: Attach` | Подключение чужих баз |
| `COPY … TO` / `COPY … FROM` | `0A000: statement is not supported: Copy` | Файловый ввод-вывод; загрузка — только через Flight `do_put` |
| `INSTALL` / `LOAD` | `0A000: statement is not supported: Install` | Расширения DuckDB не ставятся и не грузятся |
| `CREATE TABLE` без `AS SELECT` | `0A000: only CREATE TEMP TABLE … AS SELECT is supported` | Постоянные таблицы — `CREATE TABLE … AS SELECT`, каталог или `do_put` |
| `CREATE MACRO` / `CREATE INDEX` / `CREATE SEQUENCE` | `0A000: CREATE <вид> is not supported` | — |
| `CREATE VIEW` как обычный SQL | `0A000: CREATE VIEW is not supported` | Но на PG-порту `CREATE VIEW` — команда каталога и разрешена (2.3) |
| `INSERT` / `UPDATE` / `DELETE` по таблице каталога | `0A000: only temporary tables can be modified` | Каталог-таблицы только читаются |
| `EXPLAIN` / `EXPLAIN ANALYZE` | `0A000: statement is not supported: Command` | sqlglot 30.12 разбирает `EXPLAIN` как `Command`; см. 2.4 |
| `SELECT * FROM read_parquet(…)`, `query(…)`, `glob(…)` и другие функции из 4.3 | `42501: function READ_PARQUET() is not allowed` | Полный список — 4.3 |
| `SELECT * FROM 'C:/x.parquet'` | `42P01: relation "public.C:/x.parquet" does not exist` | Путь не является именем таблицы |
| `USE`, `CALL`, `ANALYZE`, `VACUUM`, `CHECKPOINT`, `TRUNCATE`, `PREPARE`, `EXECUTE`, `RESET`, `SUMMARIZE` | `0A000: statement is not supported: <узел>` | Не входят в белый список |
| `EXPORT` / `IMPORT` | `42601: syntax error` или `0A000` | Не поддерживаются |
| `BEGIN` / `COMMIT` / `ROLLBACK` | На PG-порту — no-op; на Flight — `0A000: Transaction` | См. 5.1 |
| Несколько операторов в одной строке | `42601: only one statement per query is supported` | Разделять запросы нужно на клиенте |
| Пустой запрос | `42601: empty statement` | — |

### 2.3. Команды каталога

Выполняются **только через PostgreSQL-порт** (в `parse_command`); прямой
Flight-канал их не знает и отклоняет как неподдерживаемый оператор.

| Команда | Что делает | Права и замечания |
|---|---|---|
| `CREATE DATABASE [IF NOT EXISTS] <имя> [LOCATION '<папка>']` | Создаёт базу; папка по умолчанию `data/<имя>`, схема `public` — сразу | Папка создаётся на диске |
| `CREATE SCHEMA [IF NOT EXISTS] <имя>` | Схема в текущей базе | — |
| `REGISTER TABLE [db.]schema.name FROM '<папка>' [TAGS ('a','b')]` | Внутренний синтаксис диалекта; через PG-порт **недоступен** — riffq парсит запросы DataFusion и отклоняет `REGISTER` ещё до MDTPDB. Для пользователя — `CREATE EXTERNAL TABLE` | — |
| `CREATE EXTERNAL TABLE <имя> STORED AS PARQUET LOCATION '<папка>'` | Регистрирует папку parquet как таблицу; колонки читаются `DESCRIBE read_parquet(…, union_by_name = true)`; `STORED AS PARQUET` можно опустить | Папка должна существовать и содержать `*.parquet`; данные не копируются; только parquet |
| `CREATE VIEW <имя> AS SELECT …` | Сохраняет SQL вьюхи; при чтении подставляется подзапросом с переписыванием | `CREATE` на схему |
| `DROP TABLE [IF EXISTS] <имя>` | Удаляет таблицу каталога и её запись | `DELETE`; файлы управляемой таблицы удаляются, внешняя папка — нет |
| `DROP VIEW [IF EXISTS] <имя>` | Удаляет вьюху | `DELETE` |
| `GRANT <права> ON [TABLE\|SCHEMA\|DATABASE] <объект> TO <пользователь>` | Выдаёт права | `SELECT`, `INSERT`, `CREATE`, `DELETE`, `CONNECT`, `ALL`; грант на предка действует на вложенное |
| `SELECT mdtpdb_alter_default_privileges('<действие>', '<вид>', '<права>', '<получатель>'[, '<владелец>'[, '<схема>']])` | Шаблон прав для будущих объектов (таблицы/вьюхи или схемы) | `TABLES`: `SELECT`, `INSERT`, `DELETE`, `ALL`; `SCHEMAS`: `USAGE`, `CREATE`, `ALL`; меняет владелец или суперпользователь; существующие объекты не меняются. Синтаксис `ALTER DEFAULT PRIVILEGES` отклоняется DataFusion до MDTPDB |
| `SELECT mdtpdb_query('<sql>')` | `SELECT * FROM mdtpdb_query('SELECT … ASOF JOIN …')` | Исполняет внутренний SQL в сессии в обход DataFusion; rewrite и права всё равно применяются, см. 2.3.2 |
| `SHOW DATABASES` | Список баз | Колонка `database_name` |
| `SHOW SCHEMAS` | Схемы текущей базы | Колонка `schema_name` |
| `SHOW TABLES` | Таблицы схемы по умолчанию (`public`) | Колонка `table_name`; вьюх и временных таблиц в списке нет |
| `SELECT mdtpdb_cancel('<session_id>')` | Отменяет запрос, выполняющийся в сессии | `session_id` из `mdtpdb.sessions`; `cancelled=false` для простаивающей; `42704` для неизвестной; чужую — только суперпользователь (`42501`) |
| `SELECT * FROM mdtpdb.backup_manifest` | Манифест файлового бэкапа | Только суперпользователь; каталог, managed parquet и внешние URI; см. [руководство](backup.md) |

### 2.3.1. Права по умолчанию

Штатная команда — функция:

```sql
SELECT mdtpdb_alter_default_privileges(
    'GRANT', 'TABLES', 'SELECT', 'alice', 'bob', 'public');
```

| Аргумент | Значение |
|---|---|
| 1 | `GRANT` или `REVOKE` |
| 2 | `TABLES` (таблицы и вьюхи) или `SCHEMAS` |
| 3 | права через запятую: `'SELECT, INSERT'`, `'ALL'` |
| 4 | получатель (пользователь) |
| 5 | владелец объектов; `''` — текущий пользователь |
| 6 | схема; `''` — все схемы текущей базы |

Примеры:

```sql
-- новые таблицы bob в public: alice получает SELECT
SELECT mdtpdb_alter_default_privileges(
    'GRANT', 'TABLES', 'SELECT', 'alice', 'bob', 'public');

-- новые схемы bob: alice получает USAGE
SELECT mdtpdb_alter_default_privileges(
    'GRANT', 'SCHEMAS', 'USAGE', 'alice', 'bob', '');

-- отозвать шаблон (выданные ранее гранты остаются)
SELECT mdtpdb_alter_default_privileges(
    'REVOKE', 'TABLES', 'SELECT', 'alice', 'bob', 'public');
```

Шаблон применяется при создании таблицы, вьюхи или схемы; на существующие
объекты не действует. `TABLES`: `SELECT`, `INSERT`, `DELETE`, `ALL`;
`SCHEMAS`: `USAGE`, `CREATE`, `ALL`. Менять может владелец или
суперпользователь (`42501` иначе). Синтаксис `ALTER DEFAULT PRIVILEGES`
DataFusion отклоняет до MDTPDB — используйте функцию.

### 2.3.2. Обходной путь `mdtpdb_query`

Если DataFusion отклоняет запрос, который умеет DuckDB (например, `ASOF JOIN`
с `ON`), его можно выполнить внутри сессии:

```sql
SELECT * FROM mdtpdb_query(
    'SELECT * FROM trades t ASOF JOIN quotes q '
    'ON t.symbol = q.symbol AND t.ts >= q.ts'
);
```

- внешний запрос разбирает DataFusion, внутренний — нет;
- внутренний SQL проходит обычный rewrite, права и запрет файловых функций;
- одинарные кавычки внутри SQL удваиваются (`''`);
- prepared statements поддерживаются;
- это read-обход парсера, а не способ обойти ограничения каталога.

Права включаются, как только у пользователя появляется хотя бы один грант:
пока грантов нет, доступ открыт (переходный режим). Суперпользователь может
всё.

### 2.4. Нюансы и известные дефекты

1. **Имена CTE учитывают scope.** CTE перекрывает таблицу каталога только в
   своём SQL scope; вложенные CTE, recursive CTE, одинаковые имена в разных
   scope и correlated subqueries разрешаются через
   `sqlglot.optimizer.scope`. Физическая таблица с тем же именем вне scope CTE
   по-прежнему читается из каталога. См. 2.1.1.
2. **`EXPLAIN` не работает**, хотя указан в списке разрешённых узлов:
   sqlglot 30.12 разбирает его как `Command`, и rewrite отвечает `0A000`.
   Схему запроса смотрите через `DESCRIBE`, настройки — через
   `SELECT * FROM duckdb_settings()`.
3. **`DROP TABLE` временной таблицы перехватывается каталогом.** Команда
   `DROP TABLE t` уходит в `catalog.Drop`, а не в rewrite: для временной
   таблицы это ошибка «table does not exist», а `DROP TABLE IF EXISTS t`
   вернёт успех, ничего не удалив. Временная таблица живёт до конца сессии.
4. **`SHOW ALL`** приводит к внутренней ошибке `XX000: list index out of
   range`; `SHOW` без аргумента — `0A000`. Используйте `SHOW TABLES`,
   `duckdb_settings()` или `DESCRIBE`.
5. **`TABLESAMPLE n%`** sqlglot отбрасывает — запрос молча выполнится по всей
   таблице. `USING SAMPLE` сохраняется, но превращается в `SYSTEM`.
6. **`ORDER BY … NULLS LAST`** отбрасывается при генерации (для `ASC` это
   совпадает с поведением DuckDB по умолчанию, для `DESC` и `NULLS FIRST` —
   нет).
7. **`SELECT … INTO`** не поддерживается: `42P01`.
8. **Имена баз — из каталога, а не из DuckDB.** `main.public.orders` даст
   `3D000: database "main" does not exist`, даже если база каталога
   называется иначе; используйте `orders`, `public.orders` или
   `db.schema.orders`.
9. **Текст запроса пересобирается sqlglot.** Комментарии теряются,
   `FROM orders` превращается в `SELECT * FROM …`, `list(x)` — в
   `array_agg(x)`, идентификаторы могут быть заново расставлены по кавычкам.
   Экзотический синтаксис может не пережить round-trip.
10. **Временная таблица перекрывает таблицу каталога** с тем же именем:
    односоставное имя сначала ищется среди временных таблиц сессии.
11. **`SHOW TABLES` показывает только схему по умолчанию** и не показывает
    вьюхи; для остальных схем используйте полные имена или `duckdb_*`
    (там — только объекты сессии, см. 5.2).
12. **`ASOF JOIN` недоступен на PG-порту напрямую.** DataFusion внутри riffq
    ожидает `MATCH_CONDITION`, а DuckDB использует `ON` с неравенством;
    запрос отклоняется до MDTPDB. Используйте
    `SELECT * FROM mdtpdb_query('… ASOF JOIN …')` (2.3.2) или Arrow Flight.
    Остальные необычные join-формы через PG работают: `POSITIONAL`, `SEMI`,
    `ANTI`, `LATERAL`, `NATURAL`, `USING`, `RIGHT`, `FULL`, `CROSS`.
    `ANY JOIN` в DuckDB нет.
13. **`-- комментарий` после `;` DataFusion считает вторым statement.**
    PG-фронтенд отклоняет `SELECT ...; -- note` с `42601: only one statement
    per query is supported` ещё до MDTPDB. Уберите точку с запятой перед
    inline-комментарием (`SELECT ... -- note`) или используйте блочный
    комментарий (`SELECT ... /* note */`). Это ограничение фронтенда/парсера,
    а не rewrite.

---

## 3. Типы данных

### 3.1. Как тип проходит путь

У типа в MDTPDB два независимых «потребителя», и это главный источник
расхождений:

```
parquet-файл
   │  DESCRIBE SELECT * FROM read_parquet('<папка>/**/*.parquet',
   │                                      union_by_name = true)
   ▼
DuckDB-тип строкой: "DECIMAL(18,4)", "TIMESTAMP WITH TIME ZONE", …
   │  catalog_columns.data_type — это VARCHAR, тип хранится ТЕКСТОМ
   ▼
каталог метаданных ──► pg_catalog / information_schema
   │                    _PG_TYPE_OIDS / _pg_type_oid() → OID (или 25)
   ▼
результат запроса: DuckDB → Arrow (to_arrow_reader(5000)) → riffq → PG
                      OID в RowDescription выводит riffq из Arrow-типа
```

Практические следствия:

- в каталоге **нет структурного описания типа**: только строка, которую
  вернул `DESCRIBE`. Поэтому `DECIMAL(18,4)` в `pg_catalog` выглядит как
  `numeric` без precision/scale, а `TIMESTAMP WITH TIME ZONE` — как
  `timestamp` (см. 3.4);
- OID колонок каталога считает `_pg_type_oid()`: имя приводится к верхнему
  регистру, отбрасывается всё после `(`, затем срезаются суффиксы
  ` WITH TIME ZONE` / ` WITHOUT TIME ZONE`; чего нет в словаре — получает
  `25` (`text`);
- OID колонок результата считает riffq по Arrow-типу; его таблица совпадает
  с `_PG_TYPE_OIDS` для базовых типов, но не для вложенных и не для
  `TIME`/`INTERVAL` (значения при этом теряются, см. 3.4).

### 3.2. Таблица типов

Столбец «PG в `pg_catalog`» — то, что увидит psql/BI в описании колонки
таблицы каталога (OID из `_PG_TYPE_OIDS`). Столбец «Arrow» — тип, который
DuckDB 1.5.4 отдаёт в Arrow. «Parquet» — что остаётся после записи и
обратного чтения тем же DuckDB.

| DuckDB | PG в `pg_catalog` (OID) | Arrow | Parquet (запись → чтение) | Примечание |
|---|---|---|---|---|
| `BOOLEAN` | `boolean` (16) | `bool` | BOOLEAN | — |
| `TINYINT` | `int2` (21) | `int8` | TINYINT | в PostgreSQL нет `int1` |
| `SMALLINT` | `int2` (21) | `int16` | SMALLINT | — |
| `INTEGER` | `int4` (23) | `int32` | INTEGER | — |
| `BIGINT` | `int8` (20) | `int64` | BIGINT | — |
| `HUGEINT` | `numeric` (1700) | `decimal128(38,0)` | **DOUBLE** | в parquet нет int128: точность теряется уже при записи |
| `UHUGEINT` | `text` (25) | `decimal128(38,0)` | **DOUBLE** | нет в словаре OID |
| `UTINYINT` | `int2` (21) | `uint8` | UTINYINT | — |
| `USMALLINT` | `int4` (23) | `uint16` | USMALLINT | — |
| `UINTEGER` | `int8` (20) | `uint32` | UINTEGER | — |
| `UBIGINT` | `int8` (20) | `uint64` | UBIGINT | значения > 2^63−1 приходят отрицательными |
| `REAL` | `float8` (701) в каталоге; 700 в результате | `float` | FLOAT | `DESCRIBE` называет тип `FLOAT`, поэтому в каталоге 701 |
| `FLOAT` (синоним `REAL`) | `float8` (701); 700 в результате | `float` | FLOAT | см. `REAL` |
| `DOUBLE` | `float8` (701) | `double` | DOUBLE | — |
| `DECIMAL(p,s)` / `NUMERIC` | `numeric` (1700) | `decimal128(p,s)` | DECIMAL(p,s) | `p` и `s` в `pg_catalog` не передаются |
| `VARCHAR` | `varchar` (1043) | `string` | VARCHAR | — |
| `TEXT` (синоним) | `text` (25), но `DESCRIBE` вернёт `VARCHAR` | `string` | VARCHAR | запись словаря для `TEXT` на практике не срабатывает |
| `BLOB` | `bytea` (17) | `binary` | BLOB | — |
| `DATE` | `date` (1082) | `date32[day]` | DATE | — |
| `TIME` | `time` (1083) | `time64[us]` | TIME | в PG-результате `NULL` (riffq 0.4.1) |
| `TIMETZ` | `time` (1083) | `time64[us]` без зоны | TIME WITH TIME ZONE | смещение теряется; в результате `NULL` |
| `TIMESTAMP` | `timestamp` (1114) | `timestamp[us]` | TIMESTAMP | — |
| `TIMESTAMPTZ` | `timestamp` (1114) в каталоге; 1184 в результате | `timestamp[us, tz=…]` | TIMESTAMP WITH TIME ZONE | суффикс ` WITH TIME ZONE` срезается в `_pg_type_oid` |
| `TIMESTAMP_S` | `text` (25) | `timestamp[s]` | TIMESTAMP | после parquet — микросекунды |
| `TIMESTAMP_MS` | `text` (25) | `timestamp[ms]` | TIMESTAMP | — |
| `TIMESTAMP_NS` | `text` (25) | `timestamp[ns]` | TIMESTAMP_NS | — |
| `INTERVAL` | `interval` (1186) | `month_day_nano_interval` | INTERVAL | в PG-результате `NULL` |
| `UUID` | `uuid` (2950) | `string` | UUID | в результате `varchar` (1043) |
| `JSON` | `json` (114) | `string` | JSON | в результате `text` (25); `json_extract`/`json_type` работают |
| `LIST` / `T[]` | `text` (25) | `list<T>` | LIST | в результате `text[]` (1015): примитивы — элементами-строками, вложенные — JSON-строками |
| `STRUCT` | `text` (25) | `struct<…>` | STRUCT | в результате JSON-текст (`text`, 25) |
| `MAP` | `text` (25) | `map<K,V>` | MAP | в результате JSON-объект текстом (`text`, 25) |
| `ENUM` | `text` (25) | `dictionary<…>` | VARCHAR | в parquet теряется; в результате `NULL` |
| `BIT` | `text` (25) | `binary` | VARCHAR | в результате `varchar` |
| `BIGNUM` (`VARINT`) | `text` (25) | opaque-extension | VARCHAR | — |
| `NULL` (тип `NULL`) | `text` (25) | `null` | — | результат `varchar` + `NULL` |

### 3.3. Колонки каталога хранятся как текст

`catalog_columns.data_type` — обычный `VARCHAR` (`src/mdtpdb/catalog/
duckdb_repository.py`): каталог хранит ровно ту строку, которую вернул
`DESCRIBE` по parquet. Из этого следуют три вещи:

1. **Тип в каталоге — не тип в PG.** `INTEGER[]`, `STRUCT(a INTEGER)`,
   `MAP(VARCHAR, INTEGER)`, `ENUM('a','b')` не имеют записи в
   `_PG_TYPE_OIDS` и отдаются как `text` (25).
2. **Параметры типа теряются.** `DECIMAL(18,4)` в `pg_catalog` — просто
   `numeric`; `TIMESTAMP_NS` — `text`.
3. **Точность и масштаб не восстанавливаются** при чтении
   `information_schema.columns` — riffq отдаёт только OID и nullable.

### 3.4. Расхождения, о которых стоит знать

- `TINYINT` → `int2` (21), `UTINYINT` → `int2`, `USMALLINT` → `int4`,
  `UINTEGER`/`UBIGINT` → `int8`: беззнаковые значения живут в знаковых
  PG-типах. `UBIGINT` больше 2^63−1 приходит отрицательным: проверено,
  `18446744073709551615::UBIGINT` → `-1`.
- `HUGEINT` → `numeric` (1700) и передаётся точно, но **в parquet пишется
  как `DOUBLE`**: после регистрации папки колонка станет `DOUBLE` с потерей
  точности. `UHUGEINT` — то же плюс `text` (25) в каталоге.
- `TIMESTAMPTZ`: `_pg_type_oid` срезает ` WITH TIME ZONE` и получает
  `TIMESTAMP` → **1114 в каталоге**, хотя реальный результат — 1184. BI-клиент,
  читающий `pg_catalog`, увидит timestamp без зоны.
- `REAL`/`FLOAT`: `DESCRIBE` возвращает `FLOAT`, поэтому в каталоге OID 701
  (`float8`), а фактические значения — `float4` и OID результата 700.
- `TIMESTAMP_S`/`TIMESTAMP_MS` в каталоге — `text` (25); в parquet они
  становятся `TIMESTAMP` (микросекунды). `TIMESTAMP_NS` сохраняется.
- `ENUM`, `BIT`, `BIGNUM` в parquet становятся `VARCHAR`; `UUID` и `JSON`
  сохраняют логический тип parquet.
- `TIME` и `INTERVAL`: Arrow-типы корректные, но riffq 0.4.1 отдаёт в PG
  `NULL` (проверено end-to-end на DuckDB 1.5.4 + riffq 0.4.1).
- Литералы `STRUCT`/`MAP` (`{'a': 1}`, `MAP {'k': 1}`) не проходят
  PG-парсер riffq 0.4.1 (`SQL parse error`); через Flight они работают.
  Конструкторы `struct_pack(a := 1)` и `map(['k'], [1])` выполняются на PG,
  результат приходит JSON-текстом.
- `TIMETZ` теряет смещение ещё на уровне Arrow (`time64[us]` без зоны).
- `UUID`/`JSON` в результате — `varchar`/`text` (1043/25), а не `uuid`/`json`.
- `LIST`: примитивные массивы приводятся к `text[]` (OID 1015), элементы —
  строки (`['1','2','3']`); вложенные массивы — `text[]` из JSON-строк.
  `STRUCT`/`MAP` — JSON-текст (OID 25); `ENUM` по-прежнему `NULL`.
- Преобразование делает `core/pg_types.py`; Flight возвращает нативные
  Arrow `list`/`struct`/`map` без потерь.
- `NULL`-литерал (`SELECT NULL`) имеет Arrow-тип `null` и приходит как
  `varchar`.

### 3.5. Что реально увидит клиент

Проверено на `psycopg` через тестовый riffq-сервер с результатом из DuckDB:

| Тип DuckDB | Значение в Python |
|---|---|
| `BOOLEAN` | `bool` |
| целые (`TINYINT` … `BIGINT`, беззнаковые до 2^63−1) | `int` |
| `HUGEINT` | `decimal.Decimal` |
| `REAL`, `DOUBLE` | `float` |
| `DECIMAL` | `decimal.Decimal` |
| `VARCHAR`, `UUID`, `JSON` | `str` |
| `BLOB` | `bytes` |
| `DATE` | `datetime.date` |
| `TIMESTAMP` | `datetime.datetime` |
| `TIMESTAMPTZ` | `datetime.datetime` с зоной |
| `TIME`, `INTERVAL` | `None` |
| `LIST` | `str` вида `'{1,2,3}'` |
| `STRUCT`, `MAP`, `ENUM` | `None` |
| `NULL` | `None` |

`psql` показывает всё текстом, поэтому потери `TIME`/`INTERVAL` там выглядят
как пустые значения, а не как ошибка.

### 3.6. Какие типы попадают в таблицы каталога

Таблица каталога описывается по parquet-папке (`union_by_name = true`,
файлы могут иметь разные наборы колонок), поэтому её типы — это типы
parquet-читателя DuckDB:

- базовые типы, `DECIMAL`, `DATE`/`TIME`/`TIMESTAMP`/`TIMESTAMPTZ`,
  `INTERVAL`, `BLOB`, `UUID`, `JSON` поддерживаются;
- вложенные `LIST`/`STRUCT`/`MAP` поддерживаются parquet и читаются, но в
  PostgreSQL-результате теряются (3.4);
- `HUGEINT`/`UHUGEINT` при записи в parquet становятся `DOUBLE`;
- `TIMESTAMP_S`/`TIMESTAMP_MS` — `TIMESTAMP`, `ENUM`/`BIT`/`BIGNUM` —
  `VARCHAR`;
- **CTAS во временную таблицу** сохраняет полный тип DuckDB (`HUGEINT`,
  `ENUM`, вложенные типы), но при выдаче клиенту действуют потери riffq;
- каталог нельзя «наполнить» из временной таблицы: постоянные данные
  попадают туда только через Flight `do_put` (Arrow → parquet) или
  `REGISTER TABLE`/`CREATE EXTERNAL TABLE` по готовой папке.

---

## 4. Функции

### 4.1. Что доступно

Доступны встроенные функции DuckDB 1.5.4 — ровно те, что перечисляет
`duckdb_functions()`:

| `function_type` | Строк | Имён | Что это |
|---|---:|---:|---|
| `scalar` | 1464 | 616 | скалярные; сюда же операторы `+`, `\|\|`, `~~` |
| `aggregate` | 1177 | 88 | агрегаты и оконные функции |
| `macro` | 131 | 118 | встроенные SQL-макросы |
| `table` | 127 | 87 | табличные функции для `FROM` |
| `table_macro` | 4 | 4 | табличные макросы |
| `pragma` | 45 | 45 | `PRAGMA <имя>(…)` |
| **Итого** | **2948** | **945** | |

Полный список с параметрами и возвращаемыми типами — в
[functions-appendix.md](functions-appendix.md). Там же помечены 48
заблокированных имён (⛔) и 1 не поддерживаемое (⚠️).

Пользовательских функций нет: `CREATE FUNCTION`/`CREATE MACRO` запрещены,
хотя в модели каталога есть `FunctionMetadata` — SQL-команды для неё нет.

### 4.2. Категории

Деление ниже — смысловое; в `duckdb_functions()` оконные функции отдельно не
выделены, они лежат в `aggregate`.

| Категория | Примеры | Особенности в MDTPDB |
|---|---|---|
| Агрегатные | `sum`, `avg`, `count`, `min`, `max`, `stddev`, `median`, `quantile_cont`, `approx_count_distinct`, `list`/`array_agg`, `histogram`, `arg_max`, `string_agg`, `bool_and`, `corr` | Работают; `list`/`array_agg` возвращают `LIST` — в PG-результате это строка `{…}` |
| Оконные | `row_number`, `rank`, `dense_rank`, `lag`, `lead`, `ntile`, `percent_rank`, `cume_dist`, `first_value`, `last_value`, `nth_value` | Вызываются с `OVER (…)`; в `duckdb_functions()` числятся как `aggregate` |
| Строковые | `lower`, `upper`, `length`, `substr`, `concat`, `concat_ws`, `trim`, `lpad`, `replace`, `string_split`, `contains`, `starts_with`, `format`, `md5`, `sha256` | Работают; результат — `varchar` |
| Числовые | `abs`, `ceil`, `floor`, `round`, `sqrt`, `pow`, `exp`, `ln`, `log`, `factorial`, `gcd`, `lcm`, `greatest`, `least`, `sign`, `random` | `HUGEINT`/`DECIMAL` считаются точно, но при записи в parquet теряются (3.4) |
| Дата/время | `date_trunc`, `date_part`, `date_diff`, `strftime`, `strptime`, `epoch`, `make_date`, `make_timestamp`, `age`, `time_bucket`, `last_day`, `monthname`, `current_date`, `now` | `DATE`/`TIMESTAMP`/`TIMESTAMPTZ` — ок; `TIME`/`INTERVAL` в результате `NULL` |
| Условные | `CASE`, `COALESCE`, `nullif`, `greatest`, `least` | `COALESCE` — синтаксис выражения, в `duckdb_functions()` его нет; `nullif` — макрос |
| Регулярные выражения | `regexp_matches`, `regexp_replace`, `regexp_extract`, `regexp_full_match`, `regexp_split_to_array`, `like_escape`, операторы `~~`/`!~~` | Работают на `VARCHAR`; `SIMILAR TO` — синтаксис |
| JSON | `json_extract`, `json_extract_string`, `json_value`, `json_type`, `json_valid`, `json_keys`, `from_json`, `to_json`, `json_array`, `json_object`, `json_each`, `json_tree`, `json_group_array` | `JSON` хранится как `VARCHAR` в parquet и приходит как `varchar`; часть `json_*` — макросы |
| List/struct/map | `list_transform`, `list_filter`, `list_sort`, `list_aggregate`, `list_contains`, `list_value`, `unnest`, `flatten`, `array_length`, `struct_pack`, `struct_extract`, `map`, `map_extract`, `map_keys`, `map_values`, `cardinality` | Внутри запроса работают; наружу вложенные значения теряются (3.4) |
| Табличные | `generate_series`, `range`, `unnest`, `repeat`, `json_each`, `json_tree`, `duckdb_*`, `pragma_*` | Разрешены, кроме файловых (4.3); `duckdb_*` видят только сессию, не каталог |
| Макросы | `date_add`, `nullif`, `list_append`, `json_group_array`, `current_database`, `current_schema`, `list_*` агрегаты | Встроенные SQL-макросы; создать свой нельзя |
| `PRAGMA` | `table_info`, `show_tables`, `database_size`, `version`, `platform` | Относятся к DuckDB-сессии: `PRAGMA table_info('orders')` вернёт ошибку «Table with name orders does not exist» |

### 4.3. Заблокированные функции

`src/mdtpdb/sql/rewrite.py`, константа `FORBIDDEN_FUNCTIONS`. Проверка идёт
по имени в **любом месте запроса**: как источник таблицы
(`SELECT * FROM query(…)`), как вложенный вызов
(`SELECT json_execute_serialized_sql(…)`, `json_serialize_sql(…)`) и для
`PRAGMA enable_profiling` / `PRAGMA enable_logging`. Ответ — `42501:
function <имя>() is not allowed`.

| Категория | Имена | Что закрывает |
|---|---|---|
| Чтение файлов | `read_parquet`, `parquet_scan`, `read_csv`, `read_csv_auto`, `read_json`, `read_json_auto`, `read_ndjson`, `read_text`, `read_blob`, `read_json_objects`, `read_json_objects_auto`, `read_ndjson_auto`, `read_ndjson_objects`, `sniff_csv`, `glob` | произвольные файлы и листинг папок |
| Метаданные parquet | `parquet_metadata`, `parquet_schema`, `parquet_file_metadata`, `parquet_kv_metadata`, `parquet_bloom_probe`, `parquet_full_metadata`, `add_parquet_key` | чтение и изменение любых parquet |
| Другие БД | `read_duckdb`, `copy_database`, `import_database` | чужие файлы DuckDB |
| Внешние указатели | `arrow_scan`, `arrow_scan_dumb`, `pandas_scan` | данные из памяти другого процесса |
| Профили и логи | `enable_profiling`, `enable_logging` | запись файлов на диск |
| Динамический SQL | `query`, `query_table`, `json_execute_serialized_sql`, `json_deserialize_sql`, `json_serialize_sql` | исполнение SQL в обход rewrite |
| Расширения | `sqlite_scan`/`sqlite_attach`, `postgres_scan`/`postgres_attach`/`postgres_query`, `mysql_scan`/`mysql_attach`/`mysql_query`, `delta_scan`, `iceberg_scan`/`iceberg_metadata`, `read_xlsx`, `st_read` | автозагрузка расширений и внешние источники |

Дополнительно процесс сессии при старте выполняет
`SET autoload_known_extensions=false` и `SET autoinstall_known_extensions=false`:
незнакомое имя функции больше не подтягивает расширение с диска или из сети.

### 4.4. Остаточные риски

- Фильтр работает по списку имён: если в образе DuckDB уже загружено
  расширение с функцией чтения файлов под другим именем, её нужно добавить
  в `FORBIDDEN_FUNCTIONS` вручную.
- Пользовательские `SET` меняют настройки DuckDB сессии (например,
  `enable_external_access`), но не отменяют блокировку файловых функций и не
  дают доступа к каталогу в обход rewrite.
- `CALL`, `INSTALL`, `LOAD`, `ATTACH`, `COPY` запрещены на уровне операторов
  (см. 2.2), поэтому расширения не устанавливаются и не загружаются.
- Ограничение по слотам результата (8 МиБ на батч) остаётся: очень широкие
  строки нужно ограничивать `LIMIT`/выбором колонок (5.3).

### 4.5. Чего нет

- `CREATE FUNCTION`, `CREATE MACRO`, `CREATE AGGREGATE` — запрещены;
  добавить свою функцию в сессию нельзя.
- Расширения: `INSTALL`/`LOAD` запрещены.
- `CALL`, подготовленные выражения (`PREPARE`/`EXECUTE`) — запрещены.
- Функции, читающие файлы, недоступны: имена из 4.3 блокируются, а новые
  расширения не автозагружаются (`autoload_known_extensions=false`).

---

## 5. Ограничения и советы

### 5.1. Чего нельзя и что делать вместо

| Ограничение | Почему | Что делать |
|---|---|---|
| Постоянные таблицы | `CREATE TABLE` без `TEMP` запрещён; каталог-таблицы создаются только командами каталога | `CREATE EXTERNAL TABLE`/`REGISTER TABLE` по готовой папке или загрузка Flight `do_put` |
| Транзакции | Сессия не держит транзакций; на PG-порту `BEGIN`/`COMMIT`/`ROLLBACK`/`END`/`ABORT` перехватываются и возвращают пустой результат, на Flight — `0A000` | Атомарность обеспечивает загрузка (`mode="overwrite"`) и компактизация |
| `SET search_path` | Rewrite берёт базу и схему из контекста сессии (`database`/`schema` при подключении), а не из `search_path` | Подключаться с нужными `database`/`schema` или писать `db.schema.table` |
| `USE` | Не разрешён | То же: параметры подключения или полные имена |
| `EXPLAIN` | sqlglot разбирает как `Command` | `DESCRIBE`; план — вне MDTPDB |
| `DROP` временной таблицы | Перехватывается командой каталога | Временная таблица живёт до конца сессии; создавайте её заново в новой сессии |
| CTE | Разрешается по SQL scope; обходной путь не нужен | — |
| `SHOW ALL` | Внутренняя ошибка `XX000` | `SELECT * FROM duckdb_settings()` |
| `PRAGMA table_info('…')` | Смотрит в DuckDB-каталог сессии и падает с «Table with name … does not exist» | `DESCRIBE <таблица>` |
| Прямое чтение файлов | `FORBIDDEN_FUNCTIONS` + `42501` | `CREATE EXTERNAL TABLE` или Flight `do_put` |
| Свои функции | `CREATE MACRO`/`CREATE FUNCTION` запрещены | Выразить запросом |

### 5.2. Бесполезные и опасные функции

- **Заблокированы (42501):** все функции из 4.3 — `read_parquet`, `read_csv`,
  `read_json`, `glob`, `parquet_metadata`, `read_duckdb`, `query`,
  `query_table`, `json_execute_serialized_sql`, `enable_profiling`,
  `enable_logging`, `arrow_scan`/`pandas_scan`, `sqlite_scan`/`postgres_scan`/
  `mysql_scan`, `delta_scan`/`iceberg_scan`, `read_xlsx`, `st_read` и др.
  Вместо них — таблица каталога или загрузка через Flight `do_put`.
- **Автозагрузка расширений отключена** (`autoload_known_extensions=false`,
  `autoinstall_known_extensions=false`): неизвестная функция не подтянет
  расширение с диска или из сети.
- **Вводят в заблуждение** (но безопасны): `duckdb_tables()`,
  `duckdb_views()`, `duckdb_databases()`, `duckdb_columns()` показывают
  **сессию DuckDB**, а не каталог MDTPDB: таблиц каталога там нет, зато есть
  временные. Для каталога — `SHOW TABLES`, `DESCRIBE`,
  `information_schema` (эмуляция riffq).
- **Вводят в заблуждение:** `duckdb_tables()`, `duckdb_views()`,
  `duckdb_databases()`, `duckdb_columns()` показывают **сессию DuckDB**, а не
  каталог MDTPDB: таблиц каталога там нет, зато есть временные. Для каталога —
  `SHOW TABLES`, `DESCRIBE`, `information_schema` (эмуляция riffq).
- **`PRAGMA database_size`** и подобные считают память/файлы сессии, а не
  объём данных каталога.

### 5.3. Советы по типам и результатам

1. **Приводите «хрупкие» типы к переносимым.** `TIME` и `INTERVAL` приходят
   как `NULL`; `STRUCT`/`MAP`/`ENUM` — тоже. Помогает явное приведение:
   `CAST(t AS VARCHAR)`, `epoch(t)`, `to_json(s)`.
2. **`UBIGINT`** больше 2^63−1 искажается; приводите к `VARCHAR` или
   `DECIMAL(38,0)` до выдачи клиенту.
3. **`HUGEINT` в parquet — это `DOUBLE`.** Если нужна точность, храните
   `DECIMAL(38,0)` или строку.
4. **`TIMESTAMPTZ` в `pg_catalog` выглядит как `timestamp`** (1114). Если
   BI-клиент опирается на `pg_catalog`, задавайте зону в самом запросе.
5. **Не полагайтесь на `SELECT *` для вложенных колонок**: `LIST` придёт
   строкой, `STRUCT`/`MAP` — `NULL`.
6. **Результат передаётся батчами через разделяемую память, слот 8 МиБ**
   (`SLOT_SIZE` в `core/session/sql_session_worker.py`): слишком широкие
   строки в одном батче дают ошибку «Batch … bytes > slot». Ограничивайте
   выборку (`LIMIT`, отбор колонок).
7. **Один запрос — один оператор**: не добавляйте `;`-цепочки.
8. **Временная таблица перекрывает таблицу каталога** с тем же именем —
   удобно для подмены, но легко выстрелить в ногу.
9. **Проверяйте схему через `DESCRIBE`**, а не через `PRAGMA table_info`.
10. **Для ресурсов используйте `SET mdtpdb_memory_limit`/`SET mdtpdb_threads`.**
    Они требуют права `CONNECT` на базу (или суперпользователя); память — не
    меньше 64 МиБ и не больше памяти сервера, потоки — от 1 до числа CPUs.
    Обычные `SET memory_limit`/`SET threads` тоже исполняются (это DuckDB), но
    идут мимо менеджера ресурсов: сервер переустанавливает свои значения только
    при пересчёте доли сессии, поэтому такой обход не рекомендуется.
11. **Не меняйте настройки, на которые опирается rewrite** (например,
    `SET enable_external_access = false` сломает чтение parquet-таблиц в
    сессии).

### 5.4. Границы доверия

Обходы из прежних версий закрыты: `query`, `glob`, `parquet_metadata`,
`read_duckdb`, `sniff_csv`, `read_json_objects`, `parquet_*` и другие имена
из 4.3 теперь дают `42501` в любом месте запроса, а автозагрузка расширений
отключена в процессе сессии. Проверено end-to-end: `SELECT * FROM
query('SELECT * FROM read_parquet(…)')` и `SELECT * FROM glob(…)` больше не
читают файлы.

При этом SQL-фильтр — **не песочница**: он не изолирует процесс, память и
сеть, не ограничивает пользовательские `SET` и не защищает от ошибок самого
DuckDB. Настоящая изоляция — отдельный пользователь ОС, права на папки
данных и контейнер; ограничивайте доступ к PG-порту.

---

## 6. Ссылки

- [doc/user-guide.md](user-guide.md) — подключение, команды каталога, загрузка
  данных Flight, права, мониторинг сессий.
- [doc/arch.md](arch.md) — архитектура: сессии-процессы, каталог, переписывание
  SQL, хранилище parquet.
- [doc/functions-appendix.md](functions-appendix.md) — все 2948 строк
  `duckdb_functions()` (945 имён) с параметрами, возвращаемыми типами и
  пометками ⛔/⚠️.
- `src/mdtpdb/sql/rewrite.py` — белый список операторов, `FORBIDDEN_FUNCTIONS`,
  переписывание таблиц и проверка прав.
- `src/mdtpdb/sql/dialect.py` — команды каталога в диалекте sqlglot.
- `src/mdtpdb/catalog/commands.py` — разбор `CREATE DATABASE/SCHEMA`,
  `REGISTER TABLE`, `CREATE EXTERNAL TABLE`, `CREATE VIEW`, `DROP`, `GRANT`,
  `SHOW`.
- `src/mdtpdb/protocols/pg_server.py` — `_PG_TYPE_OIDS` и эмуляция `pg_catalog`.
- `src/mdtpdb/storage/folder_parquet.py` — чтение колонок из папки parquet.
- `src/mdtpdb/core/session/sql_session_worker.py` — исполнение в сессии,
  `temp_tables`, слоты результата.

---

## Приложение: как проверялось

- Версия и полный список функций — запросы к DuckDB 1.5.4 из `.venv`:
  `duckdb_functions()`; типы и parquet-раундтрип — на временных таблицах
  с `COPY … TO`, `DESCRIBE` и `read_parquet`.
- OID колонок каталога — прямой вызов `_pg_type_oid()` из
  `pg_server.py` на строках, которые возвращает `DESCRIBE`.
- OID и значения колонок результата — тестовый riffq-сервер на
  `127.0.0.1`, `handle_query` отдаёт Arrow из DuckDB, клиент — `psycopg`.
- Операторы — прямой вызов `rewrite_sql()` на подготовленном каталоге
  (SQLSTATE из `RewriteError`).
