# MDTPDB: справочник SQL

**Движок: DuckDB 2.0.1.**

У MDTPDB нет собственного SQL-движка или диалекта. Запросы исполняет DuckDB
2.0.1 в процессе сессии. Слой MDTPDB добавляет команды каталога, проверку
прав, переписывание таблиц/view и функции/view `mdp.*`. Путь запроса
описан в [архитектуре](arch.md#путь-запроса).

Здесь перечислены только команды и функции MDTPDB, поддерживаемые в текущей
версии. Общий SQL и функции см. в разделе диалекта DuckDB ниже.

> **Тестируемые клиенты.** `psql` и JDBC/pgJDBC — обязательная часть тестовой
> матрицы; `psycopg` также используется в протокольных тестах. DBeaver —
> единственный тестируемый GUI/SQL-интерфейс. Остальные GUI-инструменты
> (DataGrip, Navicat, HeidiSQL, TablePlus, BI SQL consoles и т.п.) не
> тестируются; их совместимость не гарантируется.

## 1. Команды каталога и объектов

| Команда | Пример | Примечание |
|---|---|---|
| `CREATE DATABASE [IF NOT EXISTS] <name> [LOCATION '<path>']` | `CREATE DATABASE demo;` | При настроенных пользователях — только суперпользователь |
| `DROP DATABASE [IF EXISTS] <name>` | `DROP DATABASE demo;` | Владелец или superuser; нельзя удалить текущую или последнюю базу; каталог и managed-данные удаляются |
| `CREATE SCHEMA [IF NOT EXISTS] <name>` | `CREATE SCHEMA sales;` | Нужен `CREATE` на базе |
| `DROP SCHEMA [IF EXISTS] [db.]<name> [CASCADE\|RESTRICT]` | `DROP SCHEMA sales CASCADE;` | Владелец или superuser; по умолчанию RESTRICT; CASCADE удаляет таблицы/view схемы и managed-файлы; системную схему `mdp` удалить нельзя |
| `CREATE TYPE [IF NOT EXISTS] <name> AS ENUM ('label', ...)` | `CREATE TYPE mood AS ENUM ('sad', 'ok');` | Именованный enum-тип с PostgreSQL-идентичностью `pg_type`/`pg_enum` и автоматическим array-типом; всегда создаётся в системной схеме `mdp`; нужен `CREATE` на ней; метки уникальны |
| `ALTER TYPE <name> ADD VALUE [IF NOT EXISTS] '<label>' [BEFORE\|AFTER '<label>']` | `ALTER TYPE mood ADD VALUE 'happy' AFTER 'ok';` | Владелец или superuser; обновляет тип и все колонки, которые его используют |
| `DROP TYPE [IF EXISTS] <name>` | `DROP TYPE mood;` | Владелец или superuser; отклоняется, пока тип используется колонкой таблицы |
| `CREATE VIEW <name> AS <select>` | `CREATE VIEW sales.big AS SELECT ...` | Создатель должен читать все базовые таблицы/view |
| `CREATE EXTERNAL TABLE <name> STORED AS PARQUET LOCATION '<path>'` | `CREATE EXTERNAL TABLE events STORED AS PARQUET LOCATION '/data/events';` | Нужен `CREATE` на схеме; read-only; Hive-папки `key=value` выводятся как колонки партиций |
| `REGISTER TABLE <name> FROM '<path>'` | `REGISTER TABLE events FROM '/data/events';` | Регистрирует существующую parquet-папку |
| `TRUNCATE TABLE <name>` | `TRUNCATE TABLE sales.orders;` | Быстрый сброс managed-таблицы: один пустой parquet без scan; нужен `DELETE` |
| `DETACH TABLE <name> TO '<path>'` | `DETACH TABLE sales.orders TO '/app/data/archive/orders';` | Superuser: удаляет запись каталога и переносит папку таблицы; target вне папок всех баз |
| `ALTER TABLE <name> SET SCHEMA <schema>` | `ALTER TABLE sales.orders SET SCHEMA archive;` | Владелец или superuser; нужен `CREATE` на целевой схеме; папка managed-таблицы переносится |
| `ALTER TABLE <name> REORDER BY (<columns>) [WAIT [seconds]]` | `ALTER TABLE sales.orders REORDER BY (order_date DESC, id);` | Асинхронный layout rewrite; нужен `UPDATE`; переписывает managed parquet-файлы текущей схемы; см. ниже |
| `ALTER VIEW <name> SET SCHEMA <schema>` | `ALTER VIEW sales.big SET SCHEMA archive;` | Владелец или superuser; нужен `CREATE` на целевой схеме; ссылки view остаются привязаны к старой схеме |
| `DROP TABLE [IF EXISTS] <name>` | `DROP TABLE sales.copy;` | Нужен `DELETE` на таблице |
| `DROP EXTERNAL TABLE [IF EXISTS] <name>` | `DROP EXTERNAL TABLE events;` | Синоним `DROP TABLE`; внешняя папка не удаляется |
| `DROP VIEW [IF EXISTS] <name>` | `DROP VIEW sales.big;` | Нужен `DELETE` на view |
| `ALTER TABLE <name> OWNER TO <user_or_role>` | `ALTER TABLE sales.orders OWNER TO alice;` | Только владелец или superuser |
| `ALTER VIEW <name> OWNER TO <user_or_role>` | `ALTER VIEW sales.big OWNER TO alice;` | Только владелец или superuser |
| `ALTER SCHEMA <name> OWNER TO <user_or_role>` | `ALTER SCHEMA sales OWNER TO alice;` | Только владелец или superuser |
| `ALTER DATABASE <name> OWNER TO <user_or_role>` | `ALTER DATABASE demo OWNER TO alice;` | Только владелец или superuser |
| `REASSIGN OWNED BY <old_owner> TO <new_owner>` | `REASSIGN OWNED BY alice TO bob;` | Только superuser; переносит database, schema, table и view |
| `SHOW DATABASES` / `SHOW SCHEMAS` / `SHOW TABLES` | `SHOW TABLES;` | Списки каталога |
| `CREATE USER <name> WITH PASSWORD '<password>' [SUPERUSER]` | `CREATE USER alice WITH PASSWORD 'initial1';` | Суперпользователь; новый пользователь меняет пароль при первом входе |
| `DROP USER [IF EXISTS] <name>` | `DROP USER alice;` | Суперпользователь; объекты должны быть предварительно переназначены через `REASSIGN OWNED`; текущего пользователя удалить нельзя |
| `ALTER USER current_user WITH PASSWORD '<password>'` | `ALTER USER current_user WITH PASSWORD 'new';` | Смена своего пароля; суперпользователь может изменить чужой |

`CREATE DATABASE` создаёт запись каталога и папку данных. `CREATE SCHEMA`,
`CREATE VIEW`, `CREATE EXTERNAL TABLE`, `REGISTER TABLE`, `DROP EXTERNAL TABLE`
и `DROP USER` доступны на PostgreSQL-порту. Колонка с inline `ENUM('a', 'b')`
автоматически регистрирует именованный тип каталога (`enum_<hash>`), поэтому
DBeaver и pgJDBC видят нативный PostgreSQL enum-тип. Именованные enum-типы
хранятся в системной схеме `mdp`, поэтому `pg_type.typnamespace`/`udt_schema`
— `mdp`, а DBeaver DDL пишет `mdp.<type>`. OID PG enum-типов — динамические
OID каталога; ссылки на scalar enum используют OID типа, а `ENUM[]` —
сгенерированный array OID.

Беззнаковые целые DuckDB используют pguint-совместимые PostgreSQL-типы в
`mdp`: `uint1` для `UTINYINT`, `uint2` для `USMALLINT`, `uint4` для
`UINTEGER` и `uint8` для `UBIGINT` (массивы `_uint1`…`_uint8`). SQL/DDL
принимает как PostgreSQL-имена, так и нативные имена DuckDB; серверная
функция скриптования возвращает имена DuckDB. Значения передаются точным
десятичным текстом, потому что стандартные PostgreSQL-клиенты не знают эти
custom OID. Типы всегда доступны в `mdp`; `CREATE EXTENSION uint` не нужен
и не выполняется, потому что MDTPDB эмулирует PostgreSQL-каталог, а не
загружает C-расширение PostgreSQL. Имена `uint1`, `uint2`, `uint4`, `uint8`
и их array-формы `_uint*` зарезервированы и не могут использоваться для
ENUM-типа.

## 2. Запросы и изменение данных

| Команда | Пример | Примечание |
|---|---|---|
| `SELECT` | `SELECT region, sum(amount) FROM sales GROUP BY region` | Полный DuckDB `SELECT`: JOIN, подзапросы, CTE, окна, `QUALIFY`, set operations, `PIVOT`, `UNNEST` и т.д. |
| `WITH` (CTE) | `WITH x AS (SELECT ...) SELECT * FROM x` | Имена CTE перекрывают таблицы каталога в своём SQL scope |
| `CREATE TEMP TABLE ... AS SELECT` | `CREATE TEMP TABLE top AS SELECT * FROM sales` | Локально для сессии; источники переписываются |
| `CREATE TEMP TABLE <name> (<columns>)` | `CREATE TEMP TABLE top (id INT, amount DOUBLE)` | Локально для сессии |
| `CREATE TABLE <name> (<columns>)` | `CREATE TABLE sales.candle (time TIME, open DOUBLE)` | Создаёт пустую managed-таблицу и parquet-файл; нужен `CREATE` на схеме |
| `CREATE [OR REPLACE] TABLE ... AS SELECT` | `CREATE TABLE archive AS SELECT * FROM temp_table` | Пишет parquet и регистрирует таблицу; нужен `CREATE` на схеме; optional `/* mdtpdb_request_id=... */` перед SQL делает повтор idempotent |
| `INSERT` / `UPDATE` / `DELETE` по TEMP-таблице | `UPDATE tmp SET v = 2 WHERE id = 1` | Native DuckDB DML в сессии; без очереди/WAL; полный синтаксис DuckDB |
| `INSERT` / `UPDATE` / `DELETE` по managed-таблице | `UPDATE sales.orders SET status = 'paid' WHERE id = 1` | Асинхронный permanent DML; только базовый subset; см. ниже |
| `... WAIT [seconds]` | `DELETE FROM sales.orders WHERE id = 1 WAIT 30` | Только для permanent DML; temp DML выполняется синхронно |
| `DESCRIBE` | `DESCRIBE sales;` | Переписывается как запрос |
| `SET` | `SET threads = 2;` / `SET mdp_memory_limit = '2GB';` | Низкоуровневая настройка DuckDB; для сохраняемых allowlisted-настроек используйте `mdp_set_setting()` |
| `USE <database>` | `USE analytics;` | Переключает текущую базу сессии; также принимается `USE DATABASE <database>` |
| `KILL '<session_id>'` | `KILL '8be7128d-...';` | Завершает свою сессию или любую под суперпользователем |

`USE <database>` переключает текущую базу сессии для PostgreSQL и Flight SQL.
База должна существовать; текущая схема и временные таблицы сохраняются,
активный запрос или result stream должен быть завершён, права на объекты
продолжают проверяться для каждого последующего запроса. Неполные имена
разрешаются в новой базе; `schema.table` и `database.schema.table` по-прежнему
адресуют объекты явно. `USE` не меняет connection string и default-базу других
сессий.

Один оператор на запрос. Транзакции (`BEGIN`/`COMMIT`/`ROLLBACK`) принимаются
как no-op; изоляции и отката нет, но PostgreSQL-теги команд
(`BEGIN`/`COMMIT`/`ROLLBACK`) сохраняются для DBeaver/pgJDBC.


### Два пути DML: временные таблицы и permanent

Это главное различие DML в MDTPDB. Один и тот же `INSERT` означает два разных
режима:

| | TEMP-таблица | Managed/catalog-таблица |
|---|---|---|
| Где выполняется | процесс сессии | writer родительского процесса |
| Синтаксис | native DuckDB DML | небольшой subset MDTPDB |
| `RETURNING` / `ON CONFLICT` | поддерживаются нативно | `0A000` |
| Результат | обычный результат DuckDB | `queued` + `operation_id` |
| `WAIT` | нет | да |
| Durability | `session.duckdb` сессии | parquet + WAL/каталог |
| Очередь/WAL | нет | да |
| Права | нет, таблица локальна | `INSERT`/`UPDATE`/`DELETE` |
| После disconnect | исчезает | остаётся |

#### A. TEMP-таблицы: native DuckDB DML

Сначала создайте `CREATE TEMP TABLE`. DML по ней — обычный DuckDB SQL,
выполняется прямо в сессии:

```sql
CREATE TEMP TABLE tmp_orders (
    id BIGINT PRIMARY KEY,
    amount DOUBLE
);
INSERT INTO tmp_orders
SELECT id, amount FROM sales.orders WHERE amount > 100;

INSERT INTO tmp_orders VALUES (1001, 250.0);
INSERT INTO tmp_orders VALUES (1001, 300.0)
ON CONFLICT (id) DO UPDATE SET amount = excluded.amount
RETURNING id, amount;

UPDATE tmp_orders SET amount = amount * 1.2 WHERE id = 1001;
DELETE FROM tmp_orders WHERE id = 1001;
```

Здесь нет `WAIT`, записи в `mdp.dml_queue` и DML WAL. TEMP-таблицы исчезают
при завершении сессии. Чтобы сохранить результат, используйте
`CREATE TABLE ... AS SELECT` или Arrow Flight `do_put`.

#### B. Managed-таблицы: асинхронный permanent DML

`CREATE TABLE` (или `CREATE TABLE ... AS SELECT`) создаёт постоянную таблицу.
DML проверяется, пишется в `data/dml.wal`, ставится в очередь и выполняется
отдельным worker’ом на каждую таблицу:

```sql
CREATE TABLE sales.candle (
    "time" TIME, "open" DOUBLE, "close" DOUBLE,
    low DOUBLE, high DOUBLE, volume BIGINT
);

INSERT INTO sales.candle VALUES ('12:00:00', 1.0, 2.0, 0.5, 2.5, 100);
UPDATE sales.candle SET volume = 101 WHERE "time" = '12:00:00' WAIT 30;
DELETE FROM sales.candle WHERE volume = 0 WAIT 30;

SELECT * FROM mdp.dml_queue;  -- только superuser
```

Клиент получает `queued`; строка не обязана быть видна сразу. Используйте
`WAIT` или опрашивайте `mdp.dml_queue`.

#### Как выбрать путь

- Для промежуточных данных, преобразований и DuckDB-специфичного синтаксиса:
  `CREATE TEMP TABLE`.
- Для одиночных записей из DBeaver/JDBC: permanent DML поддерживается, но это
  очередь.
- Для массовой загрузки: Arrow Flight `do_put`.
- TEMP-таблица с тем же неквалифицированным именем перекрывает таблицу
  каталога на всю сессию: `SELECT`, `INSERT`, `UPDATE`, `DELETE` и `DROP`
  работают с TEMP-таблицей. Чтобы обратиться к постоянной таблице при
  существующей TEMP, используйте имя со схемой (`public.orders`, а не `orders`).
  Квалифицированный DML идёт через permanent-очередь.

### Permanent DML: контракт очереди

> **Правило загрузки.** Для сколько-нибудь серьёзной загрузки через permanent
> DML **всегда объединяйте строки в один `INSERT`** (сотни–тысячи строк в
> statement). Построчный INSERT — только совместимость с инструментами: он
> создаёт много мелких parquet и работает медленно. Штатный bulk-путь —
> Arrow Flight `do_put`, а не DML.

`INSERT`/`UPDATE`/`DELETE` по постоянным таблицам проверяются, пишутся в
бинарный WAL v2 (CRC32 на запись), затем принимаются в ограниченную очередь
родительского процесса. Разные таблицы обрабатываются независимыми workers;
одна таблица сохраняет FIFO-порядок. Подряд идущие `INSERT` к одной таблице
объединяются в один parquet-файл. `dml.group_fsync` опционально объединяет
fsync.
Клиент сразу получает:

```text
status        operation_id       kind      message
queued        dml_ab12cd34       update    UPDATE queued
```

### Layout таблицы: `REORDER BY`

`ALTER TABLE <name> REORDER BY (<column> [ASC|DESC] [NULLS FIRST|LAST], ...)`
— операция физического обслуживания таблицы. Она читает managed parquet-файлы,
сортирует строки средствами DuckDB, пишет новый parquet с настроенным сжатием
и атомарно заменяет manifest. Данные и схема не меняются. Выбранный sort key
может улучшить min/max статистику row groups и сжатие для запросов с фильтром
по этому ключу.

```sql
ALTER TABLE bigdata.public.events_facts
REORDER BY (event_id DESC);

ALTER TABLE bigdata.public.events_facts
REORDER BY (event_id DESC) WAIT 300;  -- дождаться завершения
```

- Задача идёт через permanent DML queue и WAL. У неё `kind=reorder`, она видна
  в `mdp.dml_queue` и сериализуется с DML по той же таблице.
- `WAIT [seconds]` опционален. PostgreSQL возвращает обычную DML-строку;
  Flight SQL Update без `WAIT` возвращает управление сразу после постановки
  задачи в очередь.
- `rows_affected` — количество переписанных строк.
- Нужно право `UPDATE` на таблицу. View, external/S3-папки и TEMP-таблицы не
  поддерживаются.
- Партиционированные таблицы переписываются по каждой активной партиции;
  глобального порядка между партициями нет. Существующие manifest партиций и
  количество строк сохраняются.
- Sort key — разовая подсказка для физического layout. Последующие
  `INSERT`/`UPDATE`/`DELETE` и compaction могут снова сделать файлы
  несортированными; при необходимости запускайте `REORDER BY` повторно.
  Для одинаковых значений sort key относительный порядок не гарантируется.
- Внешняя сортировка DuckDB использует worker `temp_directory`; для большой
  перезаписи нужно место под временные файлы в дополнение к старым и новым
  файлам таблицы.

#### Партиционированные таблицы

**Важно:** `REORDER BY` работает строго **по партициям**. Операция не
объединяет партиции и не сортирует строки между их границами.

Для партиционированной таблицы операция обрабатывает каждую активную
партицию независимо:

1. читает все parquet-файлы этой партиции;
2. сортирует их по заданным ключам `REORDER BY`;
3. пишет один новый отсортированный parquet-файл партиции;
4. атомарно заменяет manifest этой партиции.

Все активные партиции берутся под lease и фиксируются одной операцией. Это
изменение только физического layout: границы и имена партиций и количество
строк сохраняются. Каждая непустая партиция становится одним отсортированным
parquet-файлом. Пустые и неактивные партиции пропускаются.

Пример:

```sql
-- таблица партиционирована по event_date (например p2026_01, p2026_02, ...)
ALTER TABLE bigdata.public.events
REORDER BY (event_id DESC);
```

Здесь `p2026_01` сортируется по `event_id DESC`, и `p2026_02` тоже
сортируется по `event_id DESC`, но **отдельно**. Глобально отсортированной
таблицы нет: строки из `p2026_01` по-прежнему могут перемежаться со строками
из `p2026_02` по `event_id`. Для глобального порядка всё равно нужен
`ORDER BY`:

```sql
SELECT * FROM bigdata.public.events ORDER BY event_id DESC;
```

Если нужен глобальный физический порядок, используйте непартиционированную
таблицу (или измените схему партиционирования); эта команда не
перепартиционирует данные.

### Аварийный сброс WAL

```sql
SELECT * FROM mdp_dml_wal_reset('RESET');
```

Только суперпользователь. Перестаёт принимать DML, ждёт активную задачу,
отменяет ожидающие, архивирует старый WAL и создаёт новый. Литерал `'RESET'`
обязателен; это не транзакционная команда.

`WAIT` (с необязательным таймаутом в секундах) использует ту же очередь и
ждёт завершения именно этой задачи:

```sql
UPDATE sales.orders SET status = 'paid' WHERE id = 1 WAIT 30;
DELETE FROM sales.orders WHERE id = 1 WAIT 30;
```

Это совместимость с инструментами, а не основной путь загрузки. Для больших
загрузок используйте Arrow Flight (`do_put`): он передаёт данные потоком без
лишнего queue-hop, а optional `request_id` в command JSON (в Python-клиенте:
`put(..., request_id=...)`) делает повтор безопасным и возвращает записанный
результат. Для CTAS используйте ведущий hint
`/* mdtpdb_request_id=job-1 */ CREATE TABLE ... AS SELECT ...`.
Reader leases удерживают managed-файлы на время потока результата: DML и
compaction могут сохранять старые файлы, а destructive DDL при активном
читателе возвращает ошибку/откладывается; повторите DDL после завершения
запроса. Постоянный DML:

- поддерживает базовые `INSERT VALUES/SELECT`, `UPDATE`, `DELETE`; таблицы
  каталога в подзапросах `WHERE`/`USING` и квалифицированные колонки target
  переписываются каталог-rewriter-ом до запуска worker-а по файлам;
- связывает `$n`-параметры permanent DML до постановки в очередь (импорт DBeaver/JDBC);
- подряд идущие `INSERT` к одной таблице пишутся одним parquet-файлом
  (`dml.insert_batch_jobs`, по умолчанию 64; `dml.insert_batch_wait_ms`,
  по умолчанию 250 мс); batch останавливается на non-INSERT или другой таблице;
- `RETURNING` и `ON CONFLICT` возвращают `0A000`;
- требует `INSERT`, `UPDATE` или `DELETE` на таблице;
- работает только с managed-таблицами с manifest; external/S3 — read-only;
- принятые задачи пишутся в `data/dml.wal` бинарными записями v2 (CRC32,
  fsync) до ответа `queued`; после падения процесса они восстанавливаются
  при старте; `dml.group_fsync` может объединять fsync;
- статусы и ошибки видны в `mdp.dml_queue`;
- не даёт транзакций и отката. `UPDATE`/`DELETE` переписывают только те
  parquet-файлы, где есть совпадения, затем один раз меняют manifest; старые
  файлы остаются для читателей и compaction. По умолчанию file-level
  prefilter (`dml.file_prefilter=true`) сначала выполняет предикат по
  `read_parquet(..., filename=true)` и передаёт на rewrite только совпавшие
  файлы; `false` возвращает полный per-file scan;
- одну таблицу обрабатывает один worker; разные таблицы выполняются
  параллельно. `dml.max_parallel_workers` / `MDTPDB_DML_MAX_PARALLEL_WORKERS`
  ограничивает число одновременных table workers (по умолчанию 4). Порядок
  задач одной таблицы сохраняется;
- `WAIT` ждёт завершения своей задачи, а не других таблиц; ожидание
  выполняется короткими опросами состояния, поэтому долгая задача не упирается
  в 10-минутный control-plane timeout RPC;
- известное ограничение текущего riffq image: bind-параметры (`$1`/psycopg
  `%s`) в permanent DML с `WAIT` не доходят до binding и дают SQL parse error;
  используйте литералы или выполните DML без `WAIT` и ждите через
  `mdp.dml_queue`;
- in-memory dispatcher ограничен `dml.queue_size` /
  `MDTPDB_DML_QUEUE_SIZE` (по умолчанию 10000);
  при переполнении новые задачи ждут, а не теряются;
- replay WAL — at-least-once в узком окне после обновления manifest; имена
  файлов INSERT/UPDATE/DELETE содержат `operation_id`, чтобы не создавать
  дубликаты при повторе;
- per-file rewrite пишет через `.dml-staging/<operation_id>/`, затем под
  catalog lock переносит все файлы и атомарно меняет manifest.

## 3. Права

Права на объекты выдаются пользователю или роли:

```sql
GRANT SELECT ON TABLE demo.public.sales TO alice;
GRANT INSERT ON TABLE demo.public.sales TO alice;
GRANT CREATE ON SCHEMA public TO alice;
GRANT UPDATE ON TABLE demo.public.sales TO alice;
GRANT DELETE ON TABLE demo.public.sales TO alice;
GRANT CONNECT ON DATABASE demo TO alice;
GRANT SELECT ON VIEW demo.public.sales_v TO alice;

REVOKE SELECT ON TABLE demo.public.sales FROM alice;
```

Поддерживаются `SELECT`, `INSERT`, `UPDATE`, `CREATE`, `DELETE`, `CONNECT`
и `ALL`.
Право на базу или схему действует на вложенные объекты. Суперпользователь
обходит гранты. Пользователь без грантов по умолчанию не имеет доступа.

View проверяются строго: гранта на view недостаточно, если вызывающий не может
читать все таблицы/view, на которые она ссылается. Это же правило действует
для вложенных view.

### Владение

У каждой database, schema, table и view есть владелец. Владелец имеет все
права на объект; владение не зависит от `GRANT`.

```sql
ALTER TABLE demo.public.sales OWNER TO alice;
ALTER SCHEMA sales OWNER TO alice;
ALTER DATABASE demo OWNER TO alice;
REASSIGN OWNED BY alice TO bob;
```

`ALTER ... OWNER` разрешён текущему владельцу или superuser. Новый владелец
должен быть существующим пользователем или ролью. `REASSIGN OWNED` доступен
только superuser и переносит все объекты старого владельца новому. Владение
видно через `pg_class.relowner`, `pg_namespace.nspowner` и
`pg_database.datdba`.

### Перенос объектов между схемами

```sql
ALTER TABLE sales.orders SET SCHEMA archive;
ALTER VIEW sales.big_report SET SCHEMA archive;
```

Вызывающий должен владеть таблицей/view (или быть superuser) и иметь
`CREATE` на целевой схеме. Оба объекта остаются в той же базе. Папка
managed-таблицы переносится в новую схему; external/S3-таблица сохраняет
текущий путь к данным. Неквалифицированные ссылки в view перед переносом
переписываются на старую схему, а зависимые view обновляются при переносе
таблицы.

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
SELECT mdp_alter_default_privileges(
  'GRANT', 'TABLES', 'SELECT', 'alice', 'admin', 'public'
);
SELECT mdp_alter_default_privileges(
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
| `mdp_version()` | версия MDTPDB |
| `mdp_duckdb_version()` | версия движка DuckDB |
| `mdp_session_id()` | UUID текущей Flight-сессии |
| `mdp_current_user()` | аутентифицированный пользователь PostgreSQL |
| `mdp_current_database()` | выбранная база или default из конфига |
| `mdp_current_schema()` | текущая схема (`public`) |
| `mdp_uptime_seconds()` | uptime сервера |
| `mdp_catalog_version()` | версия снимка каталога |
| `mdp_is_superuser()` | является ли пользователь суперпользователем |
| `mdp_alter_default_privileges(...)` | управление правами по умолчанию |
| `mdp_import_duckdb('<path>'[, '<database>'])` | импорт файла DuckDB; только суперпользователь |
| `mdp_backup_metadata('<server-path>')` | копия каталога в отдельный DuckDB-файл; только суперпользователь |
| `mdp_full_backup('<path>', '<database>'[, ttl_seconds])` | metadata backup одной базы и hardlink-снимки; только суперпользователь |
| `mdp_replication_status()` | роль репликации, epoch, применённая версия и последняя ошибка |
| `mdp_promote_replica([force])` | перевод read-only реплики в primary; только суперпользователь |
| `mdp_query('<sql>')` | исполнение внутреннего SQL с rewrite и проверкой прав |
| `mdp_cancel('<session_id>')` | отмена выполняющегося запроса |
| `mdp_cancel_dml('<operation_id>')` | отмена queued/running permanent DML-задачи (владелец или суперпользователь); возвращает `operation_id`, `cancelled`, `status`, `error` |
| `mdp_kill('<session_id>')` | завершение сессии и её DuckDB-процесса |
| `mdp_set_setting('<name>', '<value>')` | установка allowlisted-настройки DuckDB для сессии; возвращает `name`, `previous`, `value` |
| `mdp_get_setting('<name>')` | чтение allowlisted-настройки DuckDB для сессии; возвращает `name`, `value` |
| `mdp_get_ddl('<object>')` | DDL объекта таблицы/view, сгенерированный сервером; возвращает один текстовый столбец `ddl` |

Публичные функции `mdp_*` также представлены строками `pg_proc` в схеме `mdp`, поэтому DBeaver и другие браузеры каталога PostgreSQL показывают их в папке Functions.

### Скриптинг DDL

`mdp_get_ddl` строит `CREATE TABLE`, `CREATE VIEW` или `REGISTER TABLE` по
каталогу MDTPDB. Объект можно указать без схемы, как `schema.object` или
`database.schema.object`; для неполного имени используются текущие база и
схема сессии. В скрипте используются типы каталога DuckDB: массивы остаются
`INTEGER[]`, `UUID[]`, `JSON[]`, `INTEGER[][]`, а не превращаются в
PostgreSQL-метаданные `_int4` или `ARRAY`.

```sql
SELECT mdp_get_ddl('public.sales');
SELECT mdp_get_ddl('main.public.sales') AS ddl;
SELECT * FROM mdp_get_ddl('public.sales') AS ddl;
```

`mdp_script_ddl(...)` — алиас. Функция работает через PostgreSQL и Flight SQL.
Нужен `SELECT` на объект (либо владение/суперпользователь); определение view
возвращается только тому, кому разрешён select на view.

DBeaver при генерации PostgreSQL DDL пишет массивы внутренними именами
PostgreSQL, например `bools _bool`, `ints _int4`. Это допустимые алиасы
PostgreSQL, и MDTPDB теперь принимает их в `CREATE TABLE` и
`CREATE TEMP TABLE` как `BOOLEAN[]`, `INTEGER[]`, `TEXT[]`, `TIMESTAMPTZ[]`
и остальные поддерживаемые array-типы. При этом DBeaver может терять
модификаторы элемента массива и дополнительные размерности (например,
`DECIMAL(10,2)[]` превращается в `_numeric`); для точного типа используйте
`mdp_get_ddl`. В скрипт таблицы
входят колонки, `NOT NULL`, partition key, interval/retention-политики;
существующие партиции и строки не включаются. Зарегистрированные внешние
таблицы скриптуются как `REGISTER TABLE ... FROM ... [TAGS (...)]`.

### Настройки сессии

`mdp_set_setting` — поддерживаемый способ задать параметры сессии. Большинство
имён соответствуют настройкам DuckDB; `is_duckdb_explain` — опция вывода
MDTPDB. Работает через PostgreSQL и Flight SQL, действует в пределах сессии и
повторно применяется, если DuckDB-процесс сессии перезапускается. Для чтения
фактического значения используйте `mdp_get_setting`; `current_setting` —
функция уровня DuckDB, и её совместимое представление через PostgreSQL может
отличаться.

```sql
SELECT mdp_set_setting('TimeZone', 'Europe/Moscow');
SELECT mdp_set_setting('default_collation', 'ru');
SELECT mdp_set_setting('default_order', 'DESC');

SELECT mdp_get_setting('TimeZone');
-- name = TimeZone, value = Europe/Moscow
```

Разрешённые имена (без учёта регистра):

`TimeZone`, `Calendar`, `default_collation`, `default_null_order`,
`default_order`, `preserve_insertion_order`, `integer_division`,
`ieee_floating_point_ops`, `binary_as_string`, `old_implicit_casting`,
`is_duckdb_explain`.

`is_duckdb_explain` — опция вывода MDTPDB, а не настройка DuckDB. По умолчанию
она `false` и хранится как переменная DuckDB в рамках сессии. Её можно менять
через `SET is_duckdb_explain = true` в PostgreSQL или
`mdp_set_setting('is_duckdb_explain', 'true')` в любом протоколе; `RESET
is_duckdb_explain` возвращает значение по умолчанию. `mdp_get_setting`
возвращает нормализованное `"true"` или `"false"`.

Лимиты памяти/потоков остаются отдельным resource API (`SET mdp_memory_limit`,
`SET mdp_threads`). Настройки политики расширений пользователи менять не могут.

### Вывод EXPLAIN

По умолчанию `EXPLAIN` возвращает результат в стиле PostgreSQL: один
текстовый столбец `QUERY PLAN`, по одной строке на элемент плана, с `->` для
дочерних узлов. Имена узлов DuckDB и `extra_info` сохраняются. `EXPLAIN
ANALYZE` добавляет actual time/rows и итог `Planning Time` / `Execution Time`.
Статический partition pruning добавляется секцией `Partition pruning:`. При
`explain_output = 'ALL'` текстовый вывод содержит разделы `Logical Plan`,
`Optimized Logical Plan` и `Physical Plan`.

При `is_duckdb_explain = true` `EXPLAIN` возвращает исходные столбцы DuckDB
`explain_key` / `explain_value` (включая дополнительную строку
`partition_pruning` для партиционированных таблиц). Явные `FORMAT`-опции
DuckDB (например, `EXPLAIN (FORMAT JSON)`) при включённом по умолчанию
PostgreSQL-стиле передаются как одно текстовое значение `QUERY PLAN`.

`EXPLAIN` для постоянных `INSERT`/`UPDATE`/`DELETE` не поддерживается: эти
операторы выполняются асинхронно через DML-очередь. Отправьте DML-запрос без
`EXPLAIN`; после завершения смотрите `mdp.dml_queue` и профили
(`mdp.query_profiles` / `mdp.query_profile_plan_nodes`) по его `operation_id`.

> Старые SQL-имена `mdtpdb_*` и схема `mdtpdb.*` удалены; Python-пакет и переменные окружения `MDTPDB_*` не менялись.

Системные view (запрос `SELECT * FROM mdp.<name>`):

Эти view также публикуются как PostgreSQL-views в `pg_catalog.pg_class`/`pg_views` и `information_schema.tables`/`views`, поэтому объектные браузеры вроде DBeaver показывают их в схеме `mdp`.


```text
sessions, session_metrics, resources, backup_manifest, active_queries,
database_sizes, table_sizes, system_metrics, privileges,
default_privileges, roles, compaction_status, compaction_tables,
compaction_runs, compaction_errors, compaction_files, dml_queue, dml_wal,
query_log, query_profiles, query_profile_stages, query_profile_plan_nodes,
slow_queries, recent_errors
```

`privileges`, `default_privileges`, `roles`, storage, compaction, `dml_queue`,
`dml_wal`, `query_log`, `query_profiles`, `query_profile_stages`,
`query_profile_plan_nodes`, `slow_queries` и `recent_errors` доступны только суперпользователю.
`mdp.dml_wal` показывает счётчик ошибок `append_done`/`compact`, последнюю
ошибку, фазу и operation_id. `mdp.query_log` показывает retained SQL query log;
`mdp.query_profiles` и `mdp.query_profile_stages` — ограниченные query/stage
профили; `mdp.slow_queries` и `mdp.recent_errors` — top slow и recent failed
statements. См. [Query log](query-log.md).

## 5. Диалект DuckDB

Для самого SQL MDTPDB поддерживает **диалект DuckDB 2.0.1**. SELECT-выражения,
JOIN, CTE, оконные функции, агрегаты, scalar-функции, типы и большинство
возможностей DuckDB передаются в DuckDB, кроме запрещённых операций ниже.

Документация DuckDB 2.0:

- [DuckDB 2.0 documentation](https://duckdb.org/docs/2.0/)
- [SQL functions overview](https://duckdb.org/docs/2.0/sql/functions/overview)
- [SQL statements](https://duckdb.org/docs/2.0/sql/statements/overview)

Особенности использования DuckDB SQL через MDTPDB:

- таблицы каталога виртуальные и переписываются в чтение parquet;
- один оператор на запрос;
- `STRUCT`/`MAP` возвращаются как PostgreSQL JSON (OID 114), их массивы — как `json[]` (OID 199); `LIST` использует нативные PostgreSQL array OID; нативный DuckDB `JSON` использует PostgreSQL JSON OID 114;
- Расширенные типы DuckDB доступны через SQL DDL, вставку и чтение через
  Flight, а также текстовые PostgreSQL-типы в `mdp`: `UHUGEINT` → `mdp.uint16`,
  `BIGNUM`/`VARINT` → `mdp.bignum`, `TIME_NS` → `mdp.time_ns`,
  `TIMESTAMP_NS` → `mdp.timestamp_ns`, `TIMESTAMPTZ_NS` → `mdp.timestamptz_ns`, `UNION` → `mdp.union`,
  `GEOMETRY` → `mdp.geometry`, `VARIANT` → `mdp.variant`. `HUGEINT` сохраняет
  PostgreSQL `numeric`; `TIMETZ` — `timetz`; `INTERVAL` — `interval`;
  `BIT` — `varbit`; `TIMESTAMP_S`/`TIMESTAMP_MS` — `timestamp`.
  Flight использует нативный Arrow для временных типов, interval, union и
  geometry, а для значений с потерей или без Arrow-формы — явные строковые
  extension-ы. Массивы расширенных скалярных типов на границе протоколов
  отдаются как `text[]` / `list<string>`, а SQL и `mdp_get_ddl` сохраняют
  нативный тип массива DuckDB. Фиксированные custom-имена можно использовать
  в DDL как `mdp.<name>`; `mdp.varint` — DDL-алиас `mdp.bignum`. `mdp.union` —
  тип отображения; для колонок UNION используйте нативный синтаксис
  `UNION(...)`, а исполняемые скрипты получайте через `mdp_get_ddl`;
- полная матрица типов — в [Совместимость типов](type-compatibility.md);
- файловые функции не входят в поддерживаемый диалект, хотя существуют в
  DuckDB.

Полный список функций для конкретной версии — в
[документации DuckDB 2.0](https://duckdb.org/docs/2.0/sql/functions/overview).



### Совместимость с DuckDB 2.0

MDTPDB 2.0.1 сохраняет исторический вывод `INTEGER` для нетипизированного
`NULL` и принимает старый синтаксис lambda со стрелкой наряду с новым
`lambda x: ...`. По умолчанию действуют правила DuckDB 2.0: `~`/`!~` выполняют
частичное совпадение регулярных выражений, `X'...'`/`B'...'` возвращают
`BLOB`/`BIT`, целочисленные `//` и `%` на ноль дают ошибку, а ошибка в явной
транзакции прерывает её. `TIMESTAMPTZ_NS` отдаётся как `mdp.timestamptz_ns`.
Файлы баз данных, созданные процессом DuckDB 2.0, используют storage version 69
и не открываются DuckDB 1.5; существующие catalog-файлы сохраняют свою версию
формата. См. [руководство миграции DuckDB 2.0](https://duckdb.org/docs/2.0/operations_manual/migration).

## 6. Что сейчас запрещено

Следующие операции отклоняются (`42501`, `0A000` или ошибка парсера):

- `ATTACH`, `DETACH`, `COPY`, `INSTALL`, `LOAD`, `EXPORT DATABASE`,
  `IMPORT DATABASE`;
- прямые файловые/табличные функции: `read_parquet`, `parquet_scan`,
  `read_csv`, `read_json`, `read_text`, `read_blob`, `glob`, `read_duckdb`,
  `read_single_csv_file`, `read_single_json_file`, `read_single_parquet_file`,
  `parquet_page_index`, `sqlite_scan`, `postgres_scan`, `mysql_scan`,
  `delta_scan`, `iceberg_scan` и связанные metadata-функции;
- parser/external-resource функции DuckDB 2.0: `add_grammar_extension`,
  `remove_grammar_extension`, `create_external_resource`,
  `register_external_resource`, `register_external_resource_type`,
  `deregister_external_resource`, `destroy_external_resource`;
- динамический SQL: `query`, `query_table`, `json_execute_serialized_sql`;
- профилирование/логирование: `enable_profiling`, `enable_logging`;
- постоянный `CREATE TABLE` без `AS SELECT`, `CREATE MACRO` и
  пользовательские функции;
- несколько операторов или скриптов в одном запросе;
- транзакции с реальной изоляцией и откатом;
- прямой доступ к системным view `mdp.*` через Flight.

`mdp_query('<sql>')` — поддерживаемый обходной путь для DuckDB SQL, который
иначе отклоняется DataFusion; rewrite и проверка прав всё равно применяются.

Расширения DuckDB — административная функция: задайте
`duckdb_extensions.enabled` в `server.yaml`; пользователи не могут выполнять
`INSTALL` или `LOAD`. См. [Расширения DuckDB](duckdb-extensions.md).

## Ссылки

- [Руководство пользователя](user-guide.md) — подключение, каталог, загрузка;
- [Архитектура](arch.md#путь-запроса) — путь запроса, rewrite и права;
- [Руководство администратора](admin-guide.md#роли) — роли и эксплуатация;
- [Query log](query-log.md) — SQL-история, retention и редакция;
- [Загрузка данных](data-loading.md#импорт-базы-duckdb) — импорт DuckDB;
- [DuckDB 2.0 documentation](https://duckdb.org/docs/2.0/).
