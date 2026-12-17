# MDTPDB — архитектура

Metadata-Driven Tabular Platform, DuckDB Backend.

> Снимок: 2026-12-16, ветка `main`, версия `0.4.0`, окружение Windows + Python 3.12.
> Документ описывает **целевую архитектуру** (видение) и то, **что уже
> реализовано** из неё. Расхождения помечены явно.

- Репозиторий: `https://github.com/cap83/mdtpdb`
- Версия: `0.4.0`
- Стадия: **ранняя разработка**, не для production
- Окружение: `.venv`, Python 3.12.10, Windows
- Тесты: `329 unit tests passed`; SQL-интеграция запускается отдельно.

---

## 1. Видение

MDTPDB — Metadata-Driven Tabular Platform, DuckDB Backend, у которой **два фронта**:

| Порт | Протокол | Для чего |
|---|---|---|
| `pg_port` | Postgres wire | пользователи: запросы, BI-клиенты, psql |
| `flight_port` | Arrow Flight | загрузка данных, служебные вызовы, в будущем — обмен между нодами |

Ключевые решения:

1. **Postgres — обёртка над Flight.** PG-фронтенд не исполняет SQL сам: он
   логинится в локальный Flight-сервер, получает сессию и проксирует туда
   запросы. Это оставляет один канал работы с данными и упрощает будущую
   распределённость: Flight станет протоколом обмена между нодами, а PG —
   внешним интерфейсом.
2. **Сессия = процесс.** На каждого пользователя поднимается отдельный процесс
   с собственным экземпляром DuckDB (файл сессии). Он обслуживает все запросы
   сессии и забирает на себя нагрузку.
3. **Данные — parquet, метаданные — каталог.** Постоянная таблица — это папка
   с parquet-файлами; для пользователя это невидимо. В каталоге у таблицы есть
   имя, метаданные (колонки, формат, партиции) и путь.
4. **Временные таблицы** создаются пользователем через CTAS и являются обычными
   таблицами в DuckDB-файле сессии (переживают приостановку процесса);
   таблицами DuckDB в файле сессии. В каталог они не попадают и живут,
   пока жива сессия.
5. **Переписывание SQL по каталогу** выполняется в процессе сессии: sqlglot
   заменяет `db.schema.table` на чтение parquet-пути из метаданных, и запрос
   исполняется в том же процессе.
6. **Права** — пользователи, роли, гранты на объекты каталога.
7. **Каталог метаданных** — отдельная DuckDB-база в родительском процессе
   сервера, источник истины. Процесс сессии перед каждым запросом обновляет
   свою копию метаданных.

### Целевая схема

```
                    ┌──────────────────────────── родительский процесс ───────────────────────────┐
   psql/psycopg ──► │  PG-листенер (riffq)                                                          │
   (pg_port)        │      │ auth по каталогу                                               │
                    │      └──── Flight-клиент ──┐                                                    │
                    │                            ▼                                                    │
   Flight-клиент ──►│  Flight-сервер (flight_port) ──► менеджер сессий ──► процесс сессии (DuckDB)     │
   (загрузка данных)│                                                      ▲                        │
                    │  каталог: DuckDB (metadata_db) ── Metadata service (ZMQ) ─────┘ снапшот каталога        │
                    └───────────────────────────────────────────────────────────────────────────────┘
                                                                  процесс сессии:
                                                                    DuckDB файл сессии
                                                                    sqlglot-переписывание
                                                                    временные таблицы
```

Внизу страницы: процессы сессий живут отдельно от родителя, общаются через
очереди, shared memory и сервис метаданных (ZMQ REQ/REP).

---

## 2. Что уже реализовано

| Компонент | Состояние |
|---|---|
| Каталог: модель, таблицы `catalog_*`, save/load | **работает** |
| Каталог: grants, location таблицы, JSON-списки | **работает** |
| `ensure_catalog_db` (неразрушающий bootstrap схемы) | **работает** |
| Конфиг с двумя портами | **работает** |
| Запуск сервера: каталог → метаданные → оба листенера | **работает** |
| Bootstrap из env (база, пользователь + пароль) | **работает** |
| Запуск с нуля: копирование эталона каталога | **работает** |
| База по умолчанию при пустом каталоге | **работает** |
| Команды каталога: `CREATE DATABASE/SCHEMA`, `REGISTER TABLE`, `SHOW` | **работает** |
| Permanent DML: `INSERT`/`UPDATE`/`DELETE`, `WAIT`, durable binary WAL | **работает** (раздел 6.4) |
| Per-table DML workers с общим `max_parallel_workers` | **работает** (раздел 6.4) |
| `TRUNCATE`, `DETACH`, `ALTER TABLE/VIEW ... SET SCHEMA` | **работает** (раздел 4.6) |
| Progress запроса в `mdp.active_queries` | **работает** (раздел 6.5) |
| Свой диалект sqlglot для команд каталога | **работает** |
| Arrow Flight: login/query/stream | **работает** |
| PG: handshake, auth по каталогу, SELECT, CTAS во временную таблицу | **работает** |
| PG: читаемые ошибки, сессия переживает ошибку запроса | **работает** |
| Временные таблицы в сессии (CTAS) | **работает** |
| Переписывание SQL по каталогу в сессии | **работает** (SQLGate заменён на `sql/rewrite.py`) |
| Права: проверка SELECT по грантам | **работает** (таблица/схема/база) |
| `GRANT SELECT ON … TO user` | **работает** |
| Права по умолчанию | **работает** через `mdp_alter_default_privileges(...)`; синтаксис `ALTER DEFAULT PRIVILEGES` блокирует DataFusion |
| Закрытие сессии по отключению (`logout`) | **работает** |
| Загрузка данных через Flight (`do_put`) | **работает** (parquet + регистрация) |
| Компактизация мелких parquet-файлов | **работает** (фон + ручной запуск) |
| Overwrite и удаление данных (`mode=overwrite`, `DROP TABLE/VIEW`) | **работает** |
| Вьюхи каталога (`CREATE VIEW`, inline при запросе) | **работает** |
| Права на загрузку (`INSERT`/`CREATE`/`DELETE`) | **работает** |
| Мониторинг сессий (`mdp.sessions`, `mdp.session_metrics`) | **работает** |
| Лимит числа сессий и условное деление ресурсов (доли/ОС) | **работает** |
| Запрос сессии больше ресурсов (`SET mdp_*`, право `CONNECT`) | **работает** |
| `pg_catalog` / `information_schema` для psql-клиентов | **работает** (lazy-каталог riffq) |
| Health-check и счётчики (Flight action `health`) | **работает** |
| SQL без результата (`DROP`, `SET`) | **работает** (пустой результат, не ошибка) |
| Аутентификация на Flight-порту | **работает**, если в каталоге есть пользователи |
| Отмена выполняющегося запроса | **работает** (`mdp_cancel`, Flight action `cancel`) |
| Приостановка простаивающих сессий | **работает** (DuckDB-файл сессии) |
| Сложные типы (`LIST`, `STRUCT`, `MAP`, `JSON`) | **работает**: Flight — нативно; PG — `text[]`, JSON-текст для STRUCT/MAP, JSON OID 114 для JSON |
| Prepared statements (pgJDBC/DBeaver) | **работает**; describe-фаза без side effects |
| TTL сессий | **нет** (приостановка по простою есть) |

---

## 3. Модули

| Файл | Роль |
|---|---|
| `src/mdtpdb/server.py` | точка входа: каталог, bootstrap, оба листенера, `run`/`stop` |
| `src/mdtpdb/core/config.py` | `ServerConfig`: `host`, `pg_port`, `flight_port`, `metadata_db` |
| `src/mdtpdb/core/paths.py` | `ensure_writable_dir` — понятные `StartupError` |
| `src/mdtpdb/core/errors.py` | `StartupError` |
| `src/mdtpdb/core/logger.py` | `log` (stdout) |
| `src/mdtpdb/core/auth.py` | PBKDF2-SHA256, 200k итераций |
| `src/mdtpdb/core/session/sql_session.py` | `SQLSession`: id, `current_db`, `default_catalog` |
| `src/mdtpdb/core/session/sql_session_worker.py` | процесс-воркер, shared memory, протокол слотов, suspend/resume |
| `src/mdtpdb/core/session/reaper.py` | приостановка простаивающих сессий, уборка осиротевших каталогов |
| `src/mdtpdb/core/dml/queue.py` | бинарный WAL, per-table DML-очереди/воркеры, group fsync |
| `src/mdtpdb/core/views/sessions.py` | Arrow-backed `mdp.*` system views, включая active queries |
| `src/mdtpdb/core/pg_types.py` | вложенные Arrow-типы → JSON/`text[]` для PG |
| `src/mdtpdb/catalog/metadata.py` | модель каталога, grants, dirty-tracking, версия метаданных |
| `src/mdtpdb/catalog/lock.py` | отслеживаемый catalog lock: owner, waiters |
| `src/mdtpdb/metadata_service/` | процесс сервиса метаданных, REQ/REP-транспорт, построение выборки для запроса |
| `src/mdtpdb/catalog/duckdb_repository.py` | DDL/DML из dataclass, save/load |
| `src/mdtpdb/catalog/sequence_manager.py` | `oid` и `id` (на тип) |
| `src/mdtpdb/catalog/service.py` | операции каталога: создать базу/схему, зарегистрировать таблицу, SHOW |
| `src/mdtpdb/catalog/commands.py` | разбор команд каталога (AST → dataclass) |
| `src/mdtpdb/catalog/template.py` | эталон каталога, копирование при старте, версия схемы |
| `src/mdtpdb/sql/dialect.py` | диалект sqlglot: `REGISTER TABLE`, `SHOW DATABASES/SCHEMAS`, `LOCATION` |
| `tools/build_catalog_template.py` | пересобрать эталон каталога |
| `src/mdtpdb/protocols/pg/` | пакет PG-фронтенда: `server.py`/`connection.py`, миксины, parsing helpers |
| `src/mdtpdb/protocols/flight_server.py` | `MdtpFlightServer`, middleware `session-id` |
| `packages/mdtpdb-client` | отдельный пакет `mdtpdb_client` (Flight-клиент) |
| `src/mdtpdb/protocols/flight_client.py` | compatibility re-export `MdtpFlightClient` |
| `src/mdtpdb/storage/folder_parquet.py` | интроспекция колонок parquet-папки |

---

## 4. Каталог метаданных

### 4.1 Модель

```
Metadata (корень)
└── databases: dict[str, DatabaseMetadata]
    └── schemas: dict[str, SchemaMetadata]
        ├── tables: dict[str, TableMetadata] -> columns: list[ColumnMetadata]
        ├── views: dict[str, ViewMetadata]
        └── functions: dict[str, FunctionMetadata]

Плоско в каталоге (таблицы catalog_*):
  users, roles, role_user, grants — доступ и права
```

Все сущности — dataclass-наследники `MetadataEntity` (`id`, `oid`,
`owner_oid`). `id` — локальный счётчик на тип, `oid` — глобальный.
`SequenceManager.sync_*` при загрузке поднимает счётчики выше максимальных
id, поэтому новые объекты не конфликтуют.

Типы таблиц **выводятся из дерева классов** `MetadataEntity.all()`, отдельного
реестра нет (это была причина бага: `Metadata.reset()` чистил реестр, и
после загрузки `save()` молча ничего не писал).

### 4.2 Таблицы каталога

`catalog_user`, `catalog_role`, `catalog_role_user`, `catalog_grant`,
`catalog_column`, `catalog_table`, `catalog_view`, `catalog_function`,
`catalog_schema`, `catalog_database`.

### 4.3 Типы и хранение

- скаляры: `int → INTEGER`, `str → VARCHAR`, `bytes → BLOB`, `float → DOUBLE`,
  `bool → BOOLEAN`;
- `Optional[...]` и `int | AutoID` разворачиваются до полезного типа;
- `list[str]` (`tags`, `partition_columns`) хранится **JSON-текстом** в
  VARCHAR и разбирается обратно при загрузке; `partition_columns` сейчас
  зарезервировано и не заполняется ingest/CTAS/импортом — внешние Hive-партиции
  выводит DuckDB во время запроса;
- поля с `metadata={"storage": False}` в БД не попадают: `columns`,
  `schemas`, `tables`, `views`, `functions` — это навигация в памяти.

У таблицы есть **`location`** — путь к папке parquet. Если не задан, путь
собирается из расположения базы (схема в раскладке участвует: см. раздел 9).

### 4.4 Права

- `UserMetadata`: `name`, `password_hash`, `is_superuser`;
- `RoleMetadata`: `name`;
- `RoleUserMetadata`: членство пользователя в роли;
- `GrantMetadata`: `subject_oid` (пользователь или роль), `object_kind`
  (`database`/`schema`/`table`/`view`/`function`), `object_oid`, `privilege`,
  `grantable`;
- `DefaultPrivilegeMetadata`: `owner_oid` (создатель), `database_oid`,
  `schema_oid` (`0` — все схемы), `object_kind` (`table`/`schema`),
  `subject_oid`, `privilege`, `grantable`. Шаблон применяется в момент
  создания объекта и превращается в `GrantMetadata`.

### 4.5 DDL/DML

- `create_table_if_not_exists` — нормальный старт;
- `create_table` — деструктивно, только тесты;
- `upsert` — `INSERT ... ON CONFLICT(id) DO UPDATE ... WHERE <поля изменились>`;
- `ensure_catalog_db` — создаёт отсутствующие таблицы и добавляет недостающие
  колонки через `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, ничего не удаляет;
- `save`/`load` — обход `MetadataEntity.all()`, JSON-кодеки, `resolve_links()`
  после загрузки.

### 4.6 Команды каталога (DDL)

Разбираются собственным диалектом sqlglot (`mdtpdb.sql.dialect.MdtpDuckDB`),
исполняются в родительском процессе (`CatalogService`); после изменения каталог
сохраняется, и публикуется новый снапшот для сессий.

```sql
CREATE DATABASE [IF NOT EXISTS] <name> [LOCATION '<path>']
CREATE SCHEMA   [IF NOT EXISTS] <name>
CREATE EXTERNAL TABLE <name> STORED AS PARQUET LOCATION '<folder>'
CREATE VIEW     [<schema>.]<name> AS SELECT ...
DROP TABLE|VIEW [IF EXISTS] [<schema>.]<name>
TRUNCATE TABLE  [<schema>.]<name>
DETACH TABLE    [<schema>.]<name> TO '<path>'
ALTER TABLE|VIEW [<schema>.]<name> SET SCHEMA <schema>
ALTER TABLE|VIEW|SCHEMA|DATABASE <name> OWNER TO <user_or_role>
REASSIGN OWNED BY <old_owner> TO <new_owner>
GRANT <priv> ON [TABLE|SCHEMA|DATABASE] <object> TO <user>
ALTER DEFAULT PRIVILEGES [FOR ROLE <owner>] [IN SCHEMA <schema>]
    GRANT|REVOKE <priv> ON TABLES|SCHEMAS TO|FROM <user>
SHOW DATABASES | SHOW SCHEMAS | SHOW TABLES
```

Права: `SELECT`, `INSERT`, `CREATE`, `DELETE`, `CONNECT`, `ALL`; объект
гранта — таблица, схема или база (`GRANT CREATE ON SCHEMA public TO alice`,
`GRANT CONNECT ON DATABASE analytics TO alice` — разрешает и запрос ресурсов).

- `CREATE DATABASE` без `LOCATION` создаёт папку `data/<name>`; в новой базе
  сразу есть схема `public`.
- `CREATE EXTERNAL TABLE` читает папку (глоб `**/*.parquet`, `union_by_name`),
  берёт имена/типы/nullable колонок и пишет `TableMetadata` + `ColumnMetadata`.
  Данные не копируются — в каталоге остаётся путь. `STORED AS PARQUET`
  необязателен.
  Внутренний диалект знает и `REGISTER TABLE … FROM …`, но riffq парсит запросы
  через DataFusion и такой оператор отклоняет — на PG-порту доступен только
  `CREATE EXTERNAL TABLE`.
- `GRANT … TO user` создаёт запись в `catalog_grant` (повторный грант не
  дублируется; пользователь должен существовать); права на таблицу, схему,
  базу — по `oid`.
- Права по умолчанию пишут шаблон в `catalog_default_privilege`
  (владелец/база/схема/вид объекта/получатель/право). При создании таблицы,
  вьюхи или схемы `CatalogService` применяет подходящие шаблоны: добавляет
  `GrantMetadata`; `REVOKE` удаляет только шаблон, выданные ранее гранты
  остаются. Как и в PostgreSQL, на существующие объекты шаблон не действует.
  Парсер `ALTER DEFAULT PRIVILEGES` есть, но PG-фронтенд (DataFusion внутри
  riffq) отклоняет этот синтаксис до MDTPDB, поэтому на PG-порту используется
  `SELECT mdp_alter_default_privileges(...)`.
- `SHOW` отвечает таблицей: `database_name` / `schema_name` / `table_name`.
- `TRUNCATE TABLE` пишет один пустой parquet и меняет manifest; нужен
  `DELETE`, строки не сканируются.
- `DETACH TABLE ... TO` доступен superuser: удаляет запись каталога и
  переносит managed-папку в absolute path вне всех баз.
- `ALTER TABLE|VIEW ... SET SCHEMA` требует владения объектом (или superuser)
  и `CREATE` на целевой схеме. Папка managed-таблицы переезжает; ссылки view
  перепривязываются, зависимые view обновляются.
- Ошибки (дубль, нет папки, нет схемы, нет базы) возвращаются как PG-ошибка.
- Команды каталога обрабатывает PG-фронтенд; Flight-путь их не исполняет
  (кроме загрузки `do_put`, которая сама регистрирует таблицу).
- `SELECT mdp_refresh_metadata()` (superuser) явно перезагружает
  каталог и публикует снапшот. Обычный DDL перезагрузку не делает.

---

## 5. Публикация метаданных между процессами

Метаданные хранит отдельный **процесс сервиса метаданных**. Он владеет
каноническим снимком в памяти и принимает запросы через один ZeroMQ
`REQ/REP`-сокет на `127.0.0.1`:

- родительский процесс публикует новый полный снимок после изменения каталога;
- каждый процесс сессии отправляет `resolve` для своего SQL, пользователя,
  базы и схемы;
- сервис возвращает только таблицы/view, на которые ссылается запрос, роли
  пользователя и относящиеся к нему гранты;
- сессия не получает весь каталог и не использует `mp.Manager`.

Родительский процесс сохраняет соединение с DuckDB-каталогом для
персистентности, DDL и backup. Изменения каталога сериализуются одним локом,
отслеживаются как dirty/deleted-объекты и записываются одним транзакционным
`save_changes()`. Обычный DDL **не** перезагружает каталог: источником истины
является граф в памяти, который публикуется в сервис после транзакции.
`repository.load()` используется только при старте и в
`SELECT mdp_refresh_metadata()` (superuser).

`MetadataVersion` — лёгкий счётчик для health, метрик и backup metadata;
старые in-process классы `MetadataStore`/`MetadataCache` удалены, путь сессии
использует снимок metadata service.


---

## 6. Протоколы

### 6.1 Arrow Flight

- `login` (`do_action`): тело — необязательный JSON
  `{"user", "password", "database", "schema"}`. Создаёт `SQLSessionWorker`
  (процесс + shared memory) с этим контекстом и возвращает JSON `{session_id, session_token}`.
  Если в каталоге есть пользователи, пара логин/пароль обязательна и
  проверяется — иначе PG-аутентификацию можно было обойти через Flight.
- `logout`: тело — `session_id`; закрывает процесс сессии и освобождает
  shared memory.
- `get_flight_info` — берёт `session-id` и `session-token` из middleware, передаёт SQL воркеру,
  ждёт первый батч, возвращает тикет.
- `do_get` — отдаёт `GeneratorStream` по тикету.
- `do_put` — загрузка данных: тело команды — JSON
  `{"database", "schema", "table", "mode"}`; принимает Arrow-поток, пишет
  parquet в папку таблицы, при первом появлении регистрирует её в каталоге и
  возвращает в метаданных `{database, schema, table, location, file, rows,
  columns, registered, mode}`. `mode="overwrite"` заменяет манифест (старые
  файлы потом убирает компактизация). Если в каталоге есть пользователи,
  `do_put` требует сессию (`session-id` + `session-token`) и проверяет права: `CREATE` для новой
  таблицы, `INSERT` для существующей.
- `health` — JSON со статусом: версия, uptime, число сессий, версия снапшота
  каталога, число баз, счётчики запросов/ошибок, компактизация и
  `resources` (память/ядра, лимит сессий, лимиты на сессию).
- `compact` — ручной запуск компактизации: тело JSON
  `{"database", "schema", "table", "force"}` (пустое тело — вся база).
  `force=true` (по умолчанию) игнорирует порог `min_files`; возвращает
  отчёт по каждой таблице: `compacted`, `files`, `merged_from`, `merged_to`,
  `bytes_before`, `bytes_after`. При настроенных пользователях требует
  суперпользователя.
- `list_actions` перечисляет `login`, `logout`, `health`, `compact`.

### 6.2 Postgres wire (riffq)

- Соединение → одна Flight-сессия; создаётся при первом не-каталожном запросе
  с контекстом `{user, database}`; пароль, полученный при PG-аутентификации,
  передаётся в Flight-login.
- `handle_auth` проверяет пользователя по каталогу (`verify_password`).
- riffq 0.4.1: `handle_connect` получает `metadata` (user/database/
  application_name), неизвестная база отклоняется при подключении,
  `current_schema()` отдаёт `public`, а запрос DBeaver к
  `pg_namespace`/`pg_description` с `::REGCLASS` выполняется (в 0.1.10 он падал
  в DataFusion).
- `pg_catalog` и `information_schema` обслуживает riffq (`catalog_emulation=True`)
  из живого каталога: `databases/schemas/relations/columns` читаются из
  снапшота, типы DuckDB маппятся в OID PostgreSQL. Поэтому `psql \dt`,
  `information_schema.tables` и `pg_tables` показывают зарегистрированные
  таблицы.
- `handle_query` вызывается riffq в одном потоке, поэтому тело уходит в
  `ThreadPoolExecutor` (`_run_query`): иначе долгий запрос блокирует остальные
  соединения, включая мониторинг.
- `handle_query`:
  - команды каталога (`CREATE DATABASE/SCHEMA/VIEW`,
    `CREATE EXTERNAL TABLE`, `DROP`, `GRANT`, `SHOW …`) исполняет
    `CatalogService` в родительском процессе — до Flight они не доходят;
  - запросы к `mdp.sessions` / `mdp.session_metrics` перехватываются и
    исполняются в родительском процессе над снимком сессий (см. 6.3);
  - команды транзакций (`BEGIN`/`COMMIT`/`ROLLBACK`/`START TRANSACTION` …)
    обрабатываются локально и возвращают пустой результат — сессия транзакций
    не держит;
  - остальное проксируется в Flight, где сессия переписывает SQL по каталогу;
  - таблица результата приводится к выровненным буферам (`core/arrow_align`):
    IPC-перепаковка для обычных типов и копирование широких (decimal128/256) в
    собственные буферы. arrow-rs внутри riffq отвергает буферы, выровненные
    только по 8 байт («pointer … is not aligned»);
  - ошибка возвращается через `callback(("ERROR", code, message),
    is_error=True)`: сообщение воркера формата `42P01: relation …` разбирается
    на SQLSTATE и текст; исключение из `handle_query` ломает воркер соединения;
  - при отключении клиента вызывается `logout` — процесс сессии закрывается.

Проверено end-to-end: `select count(*) from trips` (переписан в
`read_parquet`), `create temp table … as select`, ошибка `42P01`, запрет
`read_parquet` → `42501`, отказ по гранту → `42501`.

Ограничения текущего PG-слоя:

- «текущая схема» не переключается: `SET search_path` не влияет на
  переписывание, всегда `default_schema`;
- отмена запроса есть (`SELECT mdp_cancel('<session_id>')`), нет
  таймаутов и лимитов на выполнение.

### 6.3 Мониторинг сессий

Схема `mdp` (system views, читаются обычным SQL):

- `mdp.sessions`: `session_id`, `user_name`, `database_name`,
  `schema_name`, `client`, `started_at`, `state` (`running`/`idle`),
  `current_query`, `last_query`, `queries`, `memory_limit_bytes`, `threads`,
  `resource_mode` (`share`/`os`/`requested`), `requested_memory_bytes`,
  `requested_threads`, `current_query_started_at`, `progress_percent`, `locked_by`,
  `blocked_by`, `lock_state` (`holding`/`waiting`/NULL);
- `mdp.session_metrics`: `session_id`, `read_bytes`, `write_bytes`,
  `read_ops`, `write_ops` — накопительные счётчики процесса сессии;
- `mdp.resources`: одна строка — всего памяти/ядер, `resource_shares`,
  размер доли, лимиты режима `os`, `max_sessions`, `active_sessions`,
  `active_queries`;
- `mdp.active_queries`: running-запросы с duration, CPU/I/O, памятью,
  lock state и `progress_percent` (раздел 6.5);
- `mdp.dml_queue`, `mdp.compaction_*`, `mdp.database_sizes`,
  `mdp.table_sizes`, `mdp.system_metrics`, `mdp.privileges`,
  `mdp.default_privileges`, `mdp.roles`: операционные view; storage/privilege
  view требуют superuser.

Данные живут в родительском процессе, поэтому запросы к этим таблицам
перехватывает PG-фронтенд (`core.views.sessions.is_system_query`), складывает
снимок в Arrow-таблицы, регистрирует их в отдельном in-memory DuckDB под
именами `mdp.sessions`, `mdp.session_metrics`, `mdp.resources`,
`mdp.active_queries` и остальных операционных view, и исполняет запрос там —
поэтому работают `WHERE`, `JOIN`, `ORDER BY` и агрегаты.

Источники:

- состояние сессии — `SQLSessionWorker.begin_query/end_query` (`current_query`
  выставляется перед отправкой команды, сбрасывается в `finally` генератора);
- I/O — `core/proc_io.process_io()`: Windows `GetProcessIoCounters`, Linux
  `/proc/self/io`; дочерний процесс обновляет `mp.Value` после каждой команды;
- `client` — PG передаёт `ip:port` в Flight-login;
- ресурсы — `assign_session_resources` перед запросом (см. 7.1); запрос
  пользователя — `SET mdp_memory_limit` / `SET mdp_threads`.

Видимость: суперпользователь видит все сессии, остальные — только свои
(`server.sessions_snapshot(user)`).


### 6.4 Permanent DML

Permanent `INSERT`/`UPDATE`/`DELETE` обрабатывает PG-фронтенд, а не read-only
переписывание сессии:

```text
parse_dml(sql) -> DmlSpec -> проверка прав
    -> бинарный WAL + барьер durability
    -> DmlQueue (per-table ordered queues)
    -> per-table worker -> parquet rewrite / ingest -> manifest swap
    -> статус в mdp.dml_queue
```

Сначала клиент получает `queued` и `operation_id`; `WAIT` (с необязательными
секундами) ждёт завершения именно этой задачи. DML по TEMP-таблицам остаётся в
native DuckDB сессии и в эту очередь не попадает.

**Формат WAL.** `data/dml.wal` — append-only binary v2, не JSONL. Кадр:

```text
magic     8s   "MDPDML2\0"
version   B    2
type      B    1=enqueue, 2=done
flags     H    0
length    I    длина payload
crc32     I    CRC32(payload)
payload   ...  length-prefixed strings, optional int64
```

Enqueue payload: operation id, kind, database/schema/table, user, SQL, время
постановки. Done payload: operation id, status, rows, error code/text,
finished_at. WAL хранит SQL, а не строки; при восстановлении SQL парсится
заново. Старый JSONL явно отвергается.

**Групповой fsync.** `dml.group_fsync` (или `MDTPDB_DML_GROUP_FSYNC`) по
умолчанию выключен. Если включён, фоновый flusher объединяет конкурентные
enqueue в один `fsync`; ожидающие получают ack только после барьера. Границы:
`group_fsync_window_ms`, `group_fsync_max_records`,
`group_fsync_max_bytes` (YAML или `MDTPDB_DML_GROUP_FSYNC_*`).

**Workers и данные.** У одной таблицы один ordered worker; разные таблицы идут
параллельно, общий cap — `dml.max_parallel_workers`. `dml.queue_size`
ограничивает queued, не running jobs. INSERT batch пишет
`dml-<operation_id_первой_задачи>.parquet`. UPDATE/DELETE переписывают
затронутые файлы в `.dml-staging/<operation_id>/`, затем под catalog lock
переименовывают и атомарно меняют manifest; нетронутые файлы
переиспользуются. Имена: `dml-<operation_id>-NNNNNN.parquet` или
`-empty.parquet`, если строк не осталось. `mdp.dml_queue` показывает
queued/running/succeeded/failed; WAL архивируется superuser-reset.

### 6.5 Progress запроса

Прогресс измеряется **внутри child-процесса сессии**, где живёт DuckDB:

```text
parent SQLSessionWorker
  ├── mp.Value("i", 0)   query_running
  ├── mp.Value("d", -1)  query_progress
  │
  └── child process
        ├── DuckDB connection: выполняет SQL
        └── progress watcher thread (100 мс)
              if query_running:
                  conn.query_progress() -> shared Value
```

Child включает progress reporting:
`enable_progress_bar=true`, `enable_progress_bar_print=false`,
`progress_bar_time=0`. Watcher пишет `-1` в idle и процент DuckDB во время
запроса. `SQLSessionWorker.status()` в parent превращает `-1`/NaN в `NULL`,
clamp до 100 и добавляет `progress_percent` в snapshot.

Когда запрос ссылается на `mdp.active_queries`, PG-фронтенд собирает Arrow
таблицу из running-сессий, регистрирует её в in-memory DuckDB parent и
исполняет system query там. Поэтому клиент читает обычную SQL-колонку без IPC
на каждый poll.

Progress — best-effort: `NULL` для коротких запросов и операторов без оценки;
обновление примерно раз в 100 мс, история не хранится.

### 6.6 Стриминг результата и portal fetch

`pgwire` уже владеет portal extended-протокола: `Execute` несёт `max_rows`,
и portal возвращает `PortalSuspended` или `CommandComplete`. Riffq раньше
собирал все Arrow-батчи из Python C stream до построения ответа, поэтому
portal, запросивший первые 200 строк, всё равно заставлял host материализовать
всю таблицу.

`riffq-streaming.patch` переносит сбор в bounded worker:
`ArrowArrayStreamReader` читается отдельным потоком (GIL берётся на каждый
батч) и пишет в `tokio`-канал на четыре батча. Поток строк pgwire тянет из
канала только по мере потребления portal. Поэтому первая страница не зависит
от общего размера результата, а отключение клиента останавливает producer,
когда receiver уничтожен.

Python-фронтенд PG следует тому же правилу: `MdtpFlightClient.query_reader()`
возвращает Flight-поток без `read_all()`, а `pg.mixins.session._reader()` нормализует
и выравнивает батчи по одному (`normalize_batch_for_pg`,
`aligned_stream_reader`). Раньше `_reader()` вызывал Flight `query()`, где
`reader.read_all()` материализовал всю таблицу ещё до того, как riffq получал
первую страницу. Оба слоя должны оставаться ленивыми; исправление только в
riffq всё равно оставляло OOM на сервере.

Клиент всё равно должен запросить страницу: pgJDBC использует portal только
при `autoCommit=false` и `fetchSize>0`. DBeaver по умолчанию включает
auto-commit и не передаёт лимит строк; см. примечание про большие таблицы в
руководстве пользователя.

Прокрутка DBeaver может присылать новый `Parse`/`Bind` (`max_rows=200`,
`400`, `600`, ... пока предыдущий portal ещё suspended). Для повторного того же
SQL PG-соединение запускает новый результат в **новой Flight-сессии**, а
старую выводит из эксплуатации асинхронно. Это обходит зависящую от таймингов
отмену suspended-запроса DuckDB в той же one-query сессии; отмена могла
оставить устаревший `57014` или отсутствующую схему для следующего запроса.
Для другого SQL старый поток по-прежнему отменяется. Компромисс: временные
таблицы/состояние транзакции не переносятся в повторный scroll-запрос;
обычному просмотру таблиц они не нужны.

`Describe` нового statement приходит до `Execute`. Для того же SQL при активном
потоке `_handle_describe()` возвращает закэшированную PG-схему вместо запуска
ещё одного `LIMIT 0`-запроса; следующий `Execute` отменяет старый поток и
стартует новый. Без кэша describe-запрос конкурирует с suspended-запросом и
может оставить отменённое состояние для нового `Execute`.

DBeaver/pgJDBC листает unnamed portal внутри явной транзакции. Штатный
обработчик `Sync` в pgwire удалял этот portal после каждой страницы; riffq
теперь преобразует `BEGIN` в transaction start и сохраняет unnamed portal,
пока transaction status `T`, удаляя его на `COMMIT`/`ROLLBACK`. Без этого
первая страница работает, а вторая возвращает `26000 Portal not found`.

---

## 7. Сессия и воркер

`SQLSessionWorker`:

- на сессию: `SharedMemory` = 4 слота × 8 МБ, имя = `session_id`;
- control-каналы: ZeroMQ `PUSH/PULL` для команд и ответов
  (одна пара на сессию);
- `empty_queue` — небольшая multiprocessing-очередь только как пул свободных
  слотов для shared-memory протокола Arrow;
- процесс (`spawn`) открывает `duckdb.connect(session.duckdb)` — временные
  таблицы хранятся в файле сессии, а `CREATE TEMP TABLE` переписывается в
  обычный `CREATE TABLE` (TEMP снимается); в цикле:
  ждёт команду → запрашивает у сервиса метаданных таблицы/view и права,
  нужные для запроса (**после** получения команды, чтобы изменения каталога,
  сделанные пока сессия ждала, были видны) → собирает имена временных таблиц (`duckdb_tables() WHERE database_name =
  current_database()`; файл сессии) → **переписывает SQL** (`mdtpdb.sql.rewrite`) →
  `execute(...).to_arrow_reader(5000)` → каждый батч в свободный слот
  (uint32 длина + Arrow IPC) → PUSH-канал ответов;
- конец потока — `None` (батчи есть) или `("empty",)` (команда без
  результата: `DROP`, `SET`); ошибка — `("error", "42P01: текст")`;
- статус сессии: `state` (`running`/`idle`), `current_query`, `last_query`,
  `queries`, `current_query_started_at` — под `threading.Lock`, который
  исключается из pickle; I/O — `mp.Value` (`read/write` bytes и ops),
  обновляются дочерним процессом после каждой команды;
- progress — `mp.Value("d", -1.0)`; watcher в child опрашивает
  `conn.query_progress()` каждые 100 мс при `query_running`; parent
  превращает `-1` в `NULL` (раздел 6.5);
- prepared statements: riffq вызывает `handle_query` дважды — с
  `do_describe=True` (только схема) и `False` (исполнение); describe-фаза
  возвращает схему через `LIMIT 0`/пустой результат и **не выполняет**
  DDL/DML. Пустые результаты сохраняют схему (один zero-row batch), иначе
  pgwire теряет RowDescription;
- `worker.status()` отдаёт снимок для `mdp.sessions` / `session_metrics`;
- отмена: `worker.cancel()` ставит `mp.Event`; дочерний watcher-поток при
  `query_running=1` вызывает `conn.interrupt()`, DuckDB бросает
  `InterruptException` → клиенту уходит `57014`, сессия продолжает работу.
  Если сессия простаивает, `server.cancel_query()` возвращает
  `cancelled=false`; команда `SELECT mdp_cancel('<id>')` и Flight action
  `cancel` проверяют права (своя сессия или суперпользователь);
- жизненный цикл: `SQLSessionWorker` хранит путь
  `<sessions.storage_dir>/<session_id>/session.duckdb`; `suspend()` закрывает
  процесс и освобождает `SharedMemory`, оставляя файл; `ensure_started()`
  поднимает новый процесс и переоткрывает файл, поэтому временные таблицы
  переживают простой; `SessionReaper` раз в
  `max(1, min(30, idle_timeout/4))` секунд приостанавливает сессии с
  `state=idle` и `last_activity` старше `sessions.idle_timeout_seconds`
  (0 — отключено), а также удаляет каталоги сессий, которых нет среди
  активных (после grace-периода); на старте сервера каталог
  `sessions.storage_dir` очищается целиком.

Родитель читает первый элемент: `None` → «no result», кортеж → ошибка с
SQLSTATE в тексте, число → схема и `GeneratorStream`.

Ошибка команды **не убивает сессию**; `close()` шлёт `None`, ждёт процесс,
освобождает shared memory и удаляет каталог сессии.

Ограничения: нет TTL (есть приостановка по простою) и пула сессий; лимит
числа сессий есть, отмена запроса — через `mdp_cancel` / Flight action
`cancel`.

---

### 7.1 Менеджер ресурсов

`core/resources.py` — «условное» деление ресурсов:

- `detect_total_memory()` — Windows `GlobalMemoryStatusEx`, Linux
  `/proc/meminfo`; `detect_cpu_count()` — `os.cpu_count()`;
- `plan_resources()` считает доли:
  - `resource_shares` (по умолчанию 5) — на сколько частей делятся ресурсы;
  - доля памяти: `memory_per_session_mb * MB` или
    `total_memory * memory_fraction / resource_shares` (не меньше 64 МиБ);
  - доля ядер: `threads_per_session` или `max(1, cpus // resource_shares)`;
  - режим `os`: 80% памяти (как дефолт DuckDB), ядра делятся между активными
    запросами (`max(1, cpus // active_queries)`);
- `ResourcePlan.limits_for(active_queries, requested_memory, requested_threads)`:
  - `active_queries <= resource_shares` → доля (`mode="share"`);
  - больше → лимиты режима `os`, фактическое деление у ОС;
  - если пользователь запросил память/ядра → `mode="requested"`.

Применение:

- `get_flight_info` перед каждым запросом зовёт
  `server.assign_session_resources(worker)`: считает выполняющиеся запросы и
  кладёт лимиты в `mp.Value` воркера;
- дочерний процесс перед выполнением команды применяет изменившиеся лимиты:
  `SET memory_limit='<bytes>B'`, `SET threads=N`;
- Flight `login` под локом проверяет `len(workers) >= max_sessions` и бросает
  `too many sessions (max N)`; PG-фронтенд превращает это в SQLSTATE `53300`
  и сбрасывает полуоткрытый клиент, чтобы следующий запрос мог повториться.

Запрос ресурсов пользователем:

- `SET mdp_memory_limit = '2GB' | 'auto'`, `SET mdp_threads = N | 0` —
  перехватываются PG-фронтендом (`parse_resource_setting`), до DuckDB не
  доходят;
- право: суперпользователь или грант `CONNECT` на базу (`ALL` тоже подходит);
  иначе `42501`; значения проверяются (≥ 64 МиБ, ≤ всей памяти, 1..CPU) —
  иначе `22023`;
- запрос хранится в сессии и переживает запросы; `auto`/`0` возвращают
  автоматический режим;
- действующие и запрошенные лимиты видны в `mdp.sessions`
  (`memory_limit_bytes`, `threads`, `resource_mode`,
  `requested_memory_bytes`, `requested_threads`), настройки — в
  `mdp.resources` и `health.resources`.

Ограничения: доли не перераспределяются между сессиями, а в режиме `os`
память не резервируется (каждая сессия может занять до 80% RAM — за это
отвечает ОС); отдельного учёта фактически занятой памяти нет.

## 8. Переписывание SQL и права

### Путь запроса

```text
PostgreSQL-клиент (psql, psycopg, BI)
  │ PostgreSQL wire
  ▼
riffq / PG frontend
  ├─ команды каталога ──► родительский процесс: каталог DuckDB
  │                       (CREATE DATABASE, GRANT, SHOW TABLES, ...)
  │ Arrow Flight
  ▼
процесс сессии (свой DuckDB 1.5.4)
  │ sqlglot: разбор → замена таблиц/вьюх каталога на read_parquet(...)
  │         → проверка прав → генерация SQL
  ▼
DuckDB 1.5.4 → Arrow → riffq/PG wire → клиент
```

Имена таблиц каталога виртуальные: `orders` до исполнения заменяется на
`read_parquet('<путь из каталога>')`. Путь и список файлов берутся из
каталога; клиент не видит путь файловой системы. Команды каталога и
системные view `mdp.*` доступны на PostgreSQL-порту. Flight выполняет тот
же rewrite, но без PG-команд каталога и no-op транзакций.


`src/mdtpdb/sql/rewrite.py` — то, что раньше должен был делать SQLGate, но
уже подключено к процессу сессии.

Разбор — диалектом `MdtpDuckDB`. Разрешённые операторы:

- `SELECT` / `UNION`;
- `CREATE TEMP TABLE … AS SELECT` (обычный `CREATE TABLE` без `AS SELECT` —
  `0A000`);
- `CREATE [OR REPLACE] TABLE … AS SELECT` на PG-порту: дочерний процесс
  сессии сам выполняет `COPY (select) TO '<tmp>.parquet'` и атомарно
  переименовывает файл, родитель только обновляет манифест
  (`begin_promotion` / `finish_promotion`) — данные не проходят через
  shared memory и память родителя; `IF NOT EXISTS` — no-op, повтор имени —
  `42P07`, нужен грант `CREATE` на схему;
- `DROP` временных объектов; permanent `INSERT`/`UPDATE`/`DELETE` — раздел 6.4;
- `SHOW` / `DESCRIBE` / `EXPLAIN` / `SET` / `PRAGMA`.

Остальное — `0A000`. Прямое чтение файлов (`read_parquet`, `read_csv`,
`parquet_scan`, …) запрещено (`42501`) — обход каталога закрыт.

`FORBIDDEN_FUNCTIONS` проверяется для **любого** вызова в запросе (не только
`FROM`): файловые читатели, метаданные parquet, `query`/`query_table` и
`json_execute_serialized_sql` (динамический SQL), профилирование/логи,
`read_duckdb`/`copy_database`, внешние `*_scan`. Дополнительно процесс
сессии отключает автозагрузку расширений
(`autoload_known_extensions=false`, `autoinstall_known_extensions=false`),
чтобы незнакомое имя функции не подтянуло код чтения файлов.

Переписывание таблиц:

- имя разрешается как `<name>`, `<schema>.<name>`, `<db>.<schema>.<name>` по
  контексту сессии;
- если имя есть среди временных таблиц сессии — не трогаем;
- иначе ищем в каталоге и заменяем на `read_parquet('<location>')`
  (алиас сохраняется; `location` может быть вычислен из базы);
- обрабатываются **все** таблицы, включая JOIN и подзапросы;
- если таблицы нет, но есть вьюха — её SQL разбирается и переписывается
  рекурсивно, затем подставляется подзапросом `(SELECT …) AS v`.

Ошибки с SQLSTATE: `3D000` (нет базы), `3F000` (нет схемы), `42P01`
(нет таблицы), `42501` (нет прав / прямой доступ к файлу), `0A000`
(оператор не поддержан), `42601` (синтаксис).

Права (`PermissionChecker`) считаются по снапшоту каталога
(`users`/`roles`/`role_users`/`grants` публикуются в `Metadata`):

- superuser — всё;
- иначе грант нужного права (`SELECT`, `INSERT`, `CREATE`, `DELETE`,
  `CONNECT`, `ALL`) на объект или его предка (таблица → схема → база;
  сравнение по `oid`);
- если у пользователя нет ни одного гранта — доступ открыт (переходный режим).

Права проверяются и на запись: `do_put` (INSERT/CREATE), `DROP`
(DELETE), `CREATE VIEW`/`CREATE TABLE` (CREATE), `compact` (superuser),
`SET mdp_*` (CONNECT на базу).

Legacy-модуль `sqlgate` и его тест удалены: единственная реализация
переписывания теперь `sql/rewrite.py`.

---

## 9. Хранилище parquet

Раскладка: `<location базы>/<схема>/<таблица>/*.parquet`.
Пример: `C:/data/examples/main/yellow_tripdata/*.parquet` → база
`C:/data/examples`, схема `main`, таблица `yellow_tripdata`. Тестовый датасет
лежит вне репозитория (на этой машине — `C:\code\mdtpdb-data\examples`).

`folder_parquet.describe_parquet` читает колонки по глобу
`папка/**/*.parquet` с `union_by_name = true`; `load_parquet_metadata`
возвращает их как объекты каталога.

Загрузка данных (Flight `do_put`):

- папка таблицы: `location` из каталога или `<location базы>/<схема>/<таблица>`;
- файл: `part-<12 hex>.parquet`; пишется **вне лока каталога** во временный
  `.tmp` и атомарно переименовывается (`os.replace`), чтобы параллельные
  загрузки не сериализовались на записи и читатели не видели недописанный
  parquet; под локом — только обновление манифеста и публикация снапшота;
- новая таблица регистрируется по фактическим колонкам папки;
- повторная загрузка в ту же таблицу добавляет файл (append); параллельные
  append в одну таблицу не теряют файлы (манифест обновляется по свежему
  состоянию под локом);
- `mode="overwrite"` заменяет манифест одним новым файлом (старые файлы
  убирает компактизация);
- `DROP TABLE` удаляет метаданные и файлы управляемой таблицы; внешнюю папку
  (таблица без манифеста) не трогает.

Компактизация (`storage/compaction.py`):

- у управляемой таблицы есть манифест `files` (имена файлов внутри
  `location`); пустой манифест — читается вся папка (внешняя таблица);
- фоновый поток раз в `interval_seconds` находит таблицы, где мелких файлов
  (`< min_file_size_mb`) не меньше `min_files`, и склеивает их батчами по
  `target_file_size_mb` в `merged-*.parquet`;
- манифест заменяется атомарно (`apply_compaction`), поэтому сессии видят
  либо старый набор файлов, либо новый — без дублей;
- старые файлы удаляются после `grace_seconds` (уже стартовавшие запросы
  успевают дочитать); подчистка выполняется на каждом проходе по таблице,
  поэтому хвосты от прошлых склеек убираются и без новой склейки;
- ручной запуск — Flight action `compact` (одна таблица или вся база); он
  работает и при `compaction.enabled: false` и обходит порог `min_files`,
  но уважает `grace_seconds`;
- внешние таблицы без манифеста не компактизируются: подмена набора файлов
  была бы неатомарной.

---

## 10. Запуск и конфигурация

`config/server.yaml`:

```yaml
metadata_db: data/system.db
metadata_template: config/catalog_template.duckdb
default_db_name: main
default_db_path: data/main
host: 0.0.0.0
pg_port: 5432
flight_port: 8815
compaction:
  enabled: true
  interval_seconds: 60
  min_file_size_mb: 32
  min_files: 4
  target_file_size_mb: 128
  grace_seconds: 300
  defer_if_dml_pending: true
dml:
  queue_size: 10000
  insert_batch_jobs: 64
  insert_batch_wait_ms: 250
  max_parallel_workers: 4
  group_fsync: false
  group_fsync_window_ms: 5
  group_fsync_max_records: 256
  group_fsync_max_bytes: 8388608
sessions:
  max_sessions: 8
  resource_shares: 5
  memory_fraction: 0.8
  memory_per_session_mb: 0
  threads_per_session: 0
```

Загрузка (`ServerConfig.load`): дефолты при отсутствии файла, проверка типов
и диапазона портов, поддержка старого ключа `port` (маппится в `flight_port`).

Порядок старта (`MdtpServer.__init__`):

1. `ResourceManager` — определяет память/ядра и считает лимиты сессий;
2. `MetadataServiceProcess` (ZMQ REQ/REP) после загрузки каталога;
3. проверка/создание папки каталога;
4. **если файла каталога нет — он копируется из эталона**
   (`config/catalog_template.duckdb`; пересобирается
   `tools/build_catalog_template.py`);
5. `duckdb.connect(metadata_db)`;
6. `ensure_catalog_db` (создаёт таблицы, добавляет колонки),
   `ensure_meta_table` (версия схемы), проверка «каталог не новее сервера»;
7. `load_metadata`;
8. `bootstrap_from_env`: база — из `MDTPDB_DB_NAME`/`MDTPDB_DB_PATH`, иначе из
   `default_db_name`/`default_db_path`, но только если каталог пуст; пользователь —
   из `MDTPDB_USER`/`MDTPDB_PASSWORD`; сохранение;
9. `refresh_metadata` (перечитать и опубликовать снапшот);
10. `MdtpFlightServer` (bind), `MdtpPostgresServer` (bind), `CatalogService`;
11. `run`: запускается поток компактизации (если включена), Flight — в
    отдельном потоке, PG — в основном (riffq блокирует и сам обрабатывает
    сигналы); `stop` останавливает компактизацию, гасит Flight и закрывает
    каталог.

Аутентификация: пока в каталоге нет ни одного пользователя, вход открыт (в лог
пишется предупреждение). Как только пользователь создан (например,
`MDTPDB_USER`/`MDTPDB_PASSWORD` при первом запуске), включается проверка пароля.

Проверено на чистом каталоге: сервер скопировал эталон, создал базу `main`
в `data/main`, поднял оба порта; через psycopg прошли `CREATE DATABASE`,
`CREATE SCHEMA`, `REGISTER TABLE` (20 колонок из папки `yellow_tripdata`),
`SHOW DATABASES/SCHEMAS/TABLES`, а после перезапуска всё осталось в каталоге.

---

## 11. Окружение и ограничения Windows

- `.venv` Python 3.12.10; `pip install -e .` работает из метаданных.
- Версии: duckdb 1.5.4, pyarrow 24.0.0, numpy 2.5.5, sqlglot 30.12.0,
  pytest 9.1.1, riffq 0.4.1, PyYAML 6.0.4. pandas 3.0.3 опционален
  (`pip install -e ".[examples]"`).
- `riffq 0.4.1` имеет cp312-wheel только под Windows; под Linux cp312 wheel
  нет, поэтому Dockerfile собирает его из sdist в отдельной Rust-стадии,
  а release CI ставит Rust перед `pip install .`.
- Для ручной проверки PG поставлен `psycopg 3.3.9` (в зависимости проекта не
  входит).
- Песочница DSH:
  - `pip install` падает на приватных временных каталогах — нужен разовый
    полный доступ;
  - `multiprocessing.Manager()` использует именованные каналы, которые
    песочница блокирует — **сервер запускается только вне песочницы**;
  - `pytest tmp_path` создаёт каталоги с приватными правами, недоступные
    ограниченному токену — в `tests/conftest.py` своя фикстура `workdir`
    внутри проекта;
  - тесты в остальном работают в песочнице.

### Ограничения развёртывания

- один процесс сервера и один файл каталога; горизонтального масштабирования и
  failover нет;
- каталог и parquet-данные могут лежать в одной или разных локальных папках;
  standalone-сервер не координирует multi-node backup; в backup должны входить
  все смонтированные data-папки;
- Docker требует `--shm-size=1g` для более чем одной одновременной сессии;
- контейнер работает от uid/gid `10001`; `/app` доступен на запись для тестов,
  поэтому в production код можно сделать read-only, а тесты запускать отдельно;
- all-users установщик Windows регистрирует один экземпляр службы и хранит
  данные в `%ProgramData%\MDTPDB`.


---

## 12. Тесты

`329 unit tests passed`; SQL-интеграция запускается отдельно:

- `tests/unit/catalog/test_metadata.py` — типы из дерева классов, roundtrip
  каталога (JSON-списки, grants, location), регрессия «save после load»,
  PRIMARY KEY, отсутствие навигационных полей в DDL;
- `tests/unit/catalog/test_commands.py` — разбор команд каталога (включая
  `CREATE VIEW`, `CREATE TABLE … AS SELECT`, `DROP`, `GRANT … ON SCHEMA`,
  `ALTER DEFAULT PRIVILEGES`), обычный SQL не перехватывается,
  roundtrip `REGISTER TABLE`/`CREATE DATABASE` в диалекте;
- `tests/unit/catalog/test_service.py` — создание базы/схемы, регистрация
  parquet-таблицы (колонки, пути), загрузка Arrow (`ingest`: новый файл,
  append, overwrite, отсутствующая база), параллельный ingest (манифест не
  теряет файлы), вьюхи, `DROP` (метаданные + данные), права на загрузку,
  дубли, `SHOW`, права по умолчанию (применение, `REVOKE`, схема, права
  владельца);
- `tests/unit/catalog/test_template.py` — эталон каталога, копирование при
  старте, версия схемы;
- `tests/unit/core/test_config.py` — дефолты, два порта, legacy `port`,
  ошибки портов/YAML/host, блок `sessions` (значения, диапазоны, тип);
- `tests/unit/core/test_resources.py` — доли ресурсов, режим `os` при
  превышении, запрошенные лимиты, минимум на сессию, неизвестная память,
  `parse_size`, разбор `SET mdp_*`, `format_bytes`;
- `tests/unit/core/test_reaper.py` — приостановка idle-сессии (активная не
  трогается), удаление осиротевших каталогов, полная очистка storage;
- `tests/unit/core/test_pg_types.py` — STRUCT/MAP → JSON, вложенные MAP,
  NULL, примитивные списки → `text[]`, строковые списки без изменений;
- `tests/unit/protocols/test_pg_default_privileges.py` — разбор
  `mdp_alter_default_privileges(...)`, владелец/схема, ошибки вида;
- `tests/unit/protocols/test_pg_cancel.py` — разбор
  `SELECT mdp_cancel('<id>')` (включая `SELECT * FROM ...`), отказ для
  прочего SQL;
- `tests/unit/protocols/test_pg_settings.py` — клиентские `SET`
  (`application_name`, `extra_float_digits`, `SET TIME ZONE`) не уходят в
  DuckDB, а обычные `SET threads`/`SET mdp_*` не перехватываются;
- `tests/unit/core/test_sessions_view.py` — распознавание системных запросов,
  схема пустых таблиц, JOIN/FILTER по `mdp.sessions`, форма I/O-метрик;
- `tests/unit/core/test_dml_queue.py` — bounded queue, INSERT batching,
  WAL recovery/reset, binary v2 framing, отказ от старого JSON, group fsync и
  per-table параллелизм;
- `tests/unit/catalog/test_commands.py` / `test_service.py` — `TRUNCATE`,
  `DETACH`, schema moves, проверки owner/`CREATE` и зависимые view;
- `tests/unit/core/test_sessions_view.py` также покрывает `progress_percent`;
- `tests/unit/core/test_arrow_align.py` — выравнивание decimal128 (включая
  nullable), сохранение схемы пустого результата и обычных колонок;
- `tests/unit/sql/test_rewrite.py` — переписывание таблиц (квалификации, JOIN,
  CTAS, временные), запрет файлов/операторов, проверка прав, SQLSTATE;
- `tests/unit/storage/test_folder_parquet.py` — интроспекция parquet-папки,
  ошибки пустой/отсутствующей папки;
- `tests/unit/storage/test_compaction.py` — склейка мелких файлов, манифест,
  порог `min_files`, `grace`, отказ при устаревшем манифесте, пропуск
  внешних таблиц, ручной запуск (`force`, неизвестная таблица, выбор базы).

### SQL-регрессия

Сквозные SQL-тесты находятся в `tests/integration_sql`; по умолчанию они
пропускаются и запускаются только с `MDTPDB_TEST_RUN=1` на одноразовом сервере:

```bash
tests/integration_sql/run_sql_tests.sh
```

Runner собирает свежий образ, поднимает временный контейнер, прогоняет тесты
и удаляет контейнер. В Windows используется `run_sql_tests.ps1`. Покрыты DDL
каталога, CTAS, cross-database запросы, view, гранты/отзывы, роли, default
privileges, комментарии, prepared statements и DuckDB-специфичный SQL (CTE,
оконные функции, `QUALIFY`, semi/anti join, `UNNEST`, `PIVOT`).

Покрытие функций и операторов генерируется из `duckdb_functions()` скриптом
`tools/build_function_coverage.py`: 2 948 перегрузок (945 имён), 35
заблокированных имён, 1 190 простых scalar/aggregate сигнатур с `LIMIT 0` и
матрица операторов. Подробнее — `tests/integration_sql/README.md`.

Быстрый unit-набор остаётся отдельным: `329 unit tests passed`; SQL-интеграция запускается отдельно.

---
Интеграционная проверка PG+Flight выполнялась вручную (см. раздел 6.2).

---

## 13. Нюансы и дефекты

### Исправлено в этой итерации

| № | Было | Стало |
|---|---|---|
| П0-1 | `Metadata.reset()` чистил реестр → `save()` после `load()` ничего не писал | реестра нет, типы из `MetadataEntity.all()`; добавлен regression-тест |
| П0-3 | ошибка команды в воркере делала `break` и вешала клиента | ошибка передаётся кортежем, сессия продолжает жить; текст ошибки доходит до клиента |
| П1-1 | `metadata={"storage": False}` игнорировался, `tags`/`partition_columns` ломали тип | флаг учитывается, списки — JSON |
| П1-3 | `MetadataEntity` регистрировался как тип → мусорная таблица | таблица не создаётся (10 таблиц, не 11) |
| П1-7 | отладочный JSON-дамп каталога в stdout на каждый запрос | убран |
| П2-1 | `values()` с неимпортированным `fields` | метод удалён |
| — | PG: `BEGIN` от psycopg ломал воркер | транзакционные команды обрабатываются локально |
| — | PG: буферы Flight не принимались arrow-rs | результат проходит через IPC |
| — | запуск с нуля: каталог не создавался, базы не было | эталон каталога + база по умолчанию |
| — | DDL каталога отсутствовал | `CREATE DATABASE/SCHEMA`, `REGISTER TABLE`, `GRANT`, `SHOW` + свой диалект |
| П1-9 | `folder_parquet.py`: ветка с подпапками падала | модуль переписан: глоб `**/*.parquet`, `union_by_name`, понятные ошибки |
| П0-2 | SQL шёл в DuckDB без переписывания, файлы были доступны | `sql/rewrite.py`: переписывание всех таблиц, allowlist операторов, запрет `read_parquet`/`read_csv`/… |
| П0-4 | SQLGate: только первая таблица, без JOIN | заменён на `sql/rewrite.py` (JOIN, подзапросы, CTAS); legacy-модуль удалён |
| П1-4 | сессии не закрывались | `logout` при отключении PG, `close()` останавливает процесс и освобождает shared memory |
| — | проверка прав в сессии не видела пользователей (их не было в снапшоте) | `users`/`roles`/`role_users`/`grants` публикуются в `Metadata` |
| — | права были только структурой | `GRANT SELECT … TO user` + проверка при переписывании (`42501`) |
| — | данные можно было только зарегистрировать из готовой папки | Flight `do_put`: parquet + регистрация + append |
| — | psql/BI не видели каталог | `pg_catalog`/`information_schema` через lazy-каталог riffq |
| — | не было health-check и метрик | Flight action `health`, счётчики запросов/ошибок |
| — | `DROP`/`SET` в сессии были ошибкой «no result» | маркер `("empty",)` → пустой результат |
| — | мелкие загрузки копили файлы | фоновый воркер склеивает их в `merged-*.parquet`; манифест даёт атомарную подмену |
| П1-8 | Flight-порт можно было обойти без пароля | `login` требует пару логин/пароль, когда в каталоге есть пользователи |
| П1-16 | `do_put` не проверял права | `CREATE` для новой таблицы, `INSERT` для существующей; требуется сессия |
| П1-15 | не было overwrite/удаления | `mode="overwrite"` и `DROP TABLE/VIEW` (данные управляемой таблицы удаляются) |
| П1-17 | вьюхи не попадали в `pg_catalog` и не исполнялись | `CREATE VIEW`, inline-подстановка при запросе, `kind=view` в каталоге |
| П1-13 | гранты только на таблицу | `GRANT … ON SCHEMA/DATABASE`, права `INSERT/CREATE/DELETE/ALL` |
| — | изменение каталога «пока сессия спала» не подхватывалось | снапшот обновляется после получения команды, а не перед ожиданием |
| — | `sum(bigint)` (decimal128) ронял воркер riffq паникой выравнивания | `core/arrow_align` копирует широкие буферы в выровненные; IPC для остальных |
| — | долгий запрос блокировал все PG-соединения (riffq зовёт обработчик в одном потоке) | `handle_query` уходит в `ThreadPoolExecutor` |
| — | `REGISTER TABLE` не проходил парсер riffq (DataFusion) | пользовательский синтаксис — `CREATE EXTERNAL TABLE … LOCATION` |
| — | не было мониторинга сессий | `mdp.sessions` / `mdp.session_metrics`, I/O процесса, текущий запрос |
| — | не было лимита числа сессий | `sessions.max_sessions`, ошибка `53300`, слот освобождается при logout |
| — | не было лимитов памяти/ядер на сессию | `ResourceManager` + `SET memory_limit`/`SET threads` в воркере |
| — | деление ресурсов было фиксированным по `max_sessions` | доли (`resource_shares`), при превышении — режим `os` |
| — | нельзя было запросить больше ресурсов | `SET mdp_memory_limit` / `SET mdp_threads`, право `CONNECT`, видно в мониторинге |
| — | параллельная загрузка сериализовалась на записи parquet | запись вне лока каталога (`.tmp` + `os.replace`), манифест под локом |
| — | режим `os` давал каждой сессии все ядра (96 потоков на 12 ядер) | `threads = max(1, cpus // active_queries)` |
| — | повторный запрос после отказа login падал | клиент сбрасывается, следующий запрос логинится заново |

### Осталось

| № | Где | Суть | Приоритет |
|---|---|---|---|
| П1-2 | `duckdb_repository.py` | `list[ColumnMetadata]`/`dict` не поддерживаются (сейчас отсечены флагом storage) | П1 |
| П1-5 | `sql_session_worker.py` | полный снапшот каталога перед каждым запросом | П1 |
| П1-6 | `metadata.py` | публикация снапшота не атомарна (норм, пока писатель один) | П1 |
| П1-10 | сессия / `service.py` | путь из каталога (и `LOCATION`) не ограничен разрешённым корнем | П1 |
| П1-11 | `service.py` | `CREATE DATABASE` без `LOCATION` создаёт папку относительно CWD (`data/<name>`) | П1 |
| П1-12 | `sql_session_worker.py` | `SET search_path` не влияет на схему переписывания (всегда `default_schema`) | П1 |
| П1-14 | `server.py` | лимит числа сессий добавлен; простой закрывается reaper'ом, TTL нет | П1 |
| П1-18 | `storage/compaction.py` | подчистка старых файлов идёт только в проходах компактизации: при выключенном фоне и без ручных запусков хвосты остаются | П1 |
| П1-19 | `storage/compaction.py` | внешние таблицы (без манифеста) не компактизируются; `merged-*` и `part-*` не различаются по политике | П1 |
| П1-20 | `storage/compaction.py` | один воркер на сервер: большие таблицы обрабатываются последовательно, без приоритетов | П1 |
| П1-21 | `service.py` | после `overwrite` старые файлы лежат до ближайшего прохода компактизации | П1 |
| П1-22 | `protocols/pg/` | у вьюх в `information_schema.columns` нет колонок (они не хранятся) | П1 |
| П1-23 | `service.py` | грант нельзя выдать на вьюху напрямую (только на таблицу/схему/базу) | П1 |
| П1-24 | `service.py` | `DROP TABLE` внешней таблицы удаляет только метаданные — данные в чужой папке остаются (осознанно) | П2 |
| П1-25 | `sessions_view.py` | PG-соединение без запросов не видно: Flight-сессия создаётся при первом SQL | П1 |
| П1-26 | `sql_session_worker.py` | `state`/`current_query` меняются на границе команд, а не по батчам | П2 |
| П1-27 | `proc_io.py` | I/O-метрики — на процесс целиком, без разбивки по запросам | П2 |
| П1-28 | `resources.py` | доли не перераспределяются: простаивающая сессия не отдаёт свою долю | П1 |
| П1-29 | `resources.py` | нет учёта фактически занятой памяти; лимит — только `memory_limit` процесса | П2 |
| П1-30 | `resources.py` | в режиме `share` ядра (`cpu // shares`) могут простаивать при неполной загрузке | П2 |
| П1-31 | `flight_server.py` | сессия занимает слот, пока открыто соединение, даже без запросов | П2 |
| П1-32 | `server.py` | запрошенные ресурсы действуют до `auto`/переподключения, лимита времени на «повышение» нет | П2 |
| П1-33 | `server.py` | режим `os` не резервирует память: несколько сессий могут суммарно запросить больше RAM | П1 |
| П2-4 | `sqlgate/sql_gate.py` | legacy-модуль и тест удалены | — |
| П2-8 | `tests/.../test_metadata.py` | деструктивный тест на живом `data/system.db` заменён на in-memory | — |
| П2-10 | `pyproject.toml` | нет `[build-system]`; описание протокола обновлено | П2 |

---

## 14. Дорожная карта

**Фаза 1 — фундамент (сделано).**
Каталог метаданных (модель, grants, location), конфиг с двумя портами,
запуск «с нуля» (эталон каталога, база по умолчанию), команды каталога
(`CREATE DATABASE/SCHEMA`, `REGISTER TABLE`, `SHOW`) на собственном диалекте
sqlglot, PG-листенер с auth, проксирование PG → Flight, устойчивость воркера,
тесты.

**Фаза 2 — сессии и каталог в исполнении (сделано).**

- контекст сессии (`user`, `database`) через Flight login, `logout` при
  отключении;
- переписывание SQL по каталогу в процессе сессии (JOIN, CTAS, временные
  таблицы), allowlist операторов, запрет прямого доступа к файлам;
- проверка прав по `catalog_grant` + команда `GRANT SELECT … TO user`;
- ошибки с SQLSTATE.

Осталось из фазы 2: `SET search_path`, гранты на
схему/базу через SQL.

**Фаза 3 — данные и совместимость (сделано).**

- загрузка данных через Flight (`do_put` → parquet + регистрация, append);
- `pg_catalog`/`information_schema` через lazy-каталог riffq (`psql \dt`);
- health-check и счётчики (Flight action `health`);
- SQL без результата (`DROP`, `SET`) — пустой результат, не ошибка;
- фоновая компактизация мелких parquet-файлов с манифестом и ручной запуск
  (`Flight action compact`);
- overwrite и удаление данных (`mode="overwrite"`, `DROP TABLE/VIEW`);
- права на загрузку (`INSERT`/`CREATE`) и удаление (`DELETE`), гранты на
  схему и базу;
- вьюхи каталога (`CREATE VIEW`, inline-подстановка, `kind=view` в `pg_catalog`);
- пароль в Flight-login, обязательная сессия для `do_put`/`compact`;
- мониторинг сессий: `mdp.sessions` / `mdp.session_metrics` (старт,
  текущий запрос, I/O процесса);
- лимит числа сессий и условное деление ресурсов: доли, режим `os`, запрос
  ресурсов командой с правом `CONNECT` (`health.resources`,
  `mdp.resources`).

Осталось из фазы 3: структурные логи, колонки вьюх в `information_schema`,
гранты на вьюхи, ограничение разрешённых путей.

**Фаза 4 — DML и наблюдаемость (сделано).**

- очередь permanent `INSERT`/`UPDATE`/`DELETE` с `WAIT`;
- бинарный WAL v2 с опциональным group fsync;
- per-table workers с общим лимитом параллелизма;
- `TRUNCATE`, `DETACH`, `ALTER TABLE/VIEW ... SET SCHEMA`;
- DuckDB progress в `mdp.active_queries`;
- deferral compaction при pending DML.

**Фаза 5 — распределённость (следующая).**

- Flight как протокол между нодами (обмен снапшотами каталога и данными);
- несколько узлов исполнения, маршрутизация сессий;
- репликация/кэш каталога;
- после контракта 1.0 открыты две развилки: специализация на time-series/
  метриках или далёкая agent-native перспектива с кодовым именем **ansodp**:
  специализированные агенты (оптимизация хранения, распределённое выполнение
  запросов) управляют MDTPDB-нодами через удобный Flight API.

---

## 15. Открытые вопросы

1. **Права.** Гранулярность: объект/колонка? Что значит `GRANT ALL`? Как
   хранить наследование ролей (сейчас только плоские `RoleUser`)?
2. **Временные таблицы.** Нужно ли их видеть в `pg_catalog` сессии (да) и
   как отличать от постоянных при переписывании: проверка по каталогу +
   список временных в сессии?
3. **Запись.** Permanent DML уже есть через очередь (раздел 6.4).
   Остаются вопросы изоляции/транзакций, настройки backpressure и дефолтов
   group fsync.
4. **Транзакции.** Сейчас `BEGIN/COMMIT` — пустышки. Нужны ли реальные
   транзакции в сессии (DuckDB поддерживает) и что считать атомарным при
   записи parquet?
5. **Аутентификация Flight.** Пароль через `do_action("login", body=JSON)`?
   Общие пользователи с PG?
6. **Жизненный цикл сессии.** TTL, лимит одновременных сессий, пул
   процессов.
7. **Загрузка данных.** Формат `do_put`: один файл = одна таблица? Кто
   создаёт запись в каталоге — клиент или сервер?
8. **Каталог.** Остаётся локальной DuckDB или выносится в отдельный сервис?
   Нужна ли версионность метаданных?
9. **pg_catalog.** Включать эмуляцию riffq (просто) или отдавать каталог
   глазами DuckDB?
10. **Мультиузловой режим.** Кто владеет каталогом, как раздаются сессии.

---

## 16. Обзор безопасности

Дата: 2026-12-16 · Версия: 0.4.0 + текущие изменения `main`.

Это обзор сетевой поверхности: PostgreSQL wire, Arrow Flight, endpoint
метрик, аутентификация, проверки каталога и дефолтное развёртывание. Это не
формальный penetration test.

### Сводка

| Критичность | Находка |
|---|---|
| **Закрыто** | TLS в PostgreSQL теперь принудительный: встроенный TLS-only listener отклоняет plaintext startup. |
| **Закрыто** | Сессии Flight теперь требуют отдельный случайный `session-token` в дополнение к UUID сессии. |
| **Высокая** | При пустом каталоге пользователей аутентификация открыта; Docker Compose содержит `admin` / `secret`. Такой сервер нельзя выставлять в сеть. |
| **Средняя** | Метрики по умолчанию только на loopback, но bearer-токен опционален, TLS по умолчанию выключен. |
| **Средняя** | Нет rate limiting/lockout для PG/Flight; пароли можно перебирать. |
| **Средняя** | Нет statement timeout; пользователь с доступом может надолго занять сессию. Лимиты сессий помогают, но не заменяют таймауты. |
| **Средняя** | SQL пишется в INFO-лог (`pg: query ... sql=...`). Чувствительные значения попадают в логи. |
| **Низкая** | Flight action `health` отдаёт версию, лимиты и счётчики без сессии. |
| **Низкая** | Примеры публикуют PG/Flight на все интерфейсы; нужен firewall. |

### Что уже защищено

- Пароли хранятся как PBKDF2-SHA256, 200 000 итераций, случайная соль;
  сравнение constant-time (`core/auth.py`).
- SQL rewrite блокирует `ATTACH`, `COPY`, `INSTALL`, `LOAD` и прямые файловые
  функции (`read_parquet`, `read_csv`).
- Гранты каталога проверяются до запроса; `mdp_query` также проходит
  обычный rewrite и проверку прав.
- Контейнер работает от непривилегированного пользователя `mdtpdb`.
- Prepared statements не выполняют DDL/DML на фазе describe.
- Flight TLS не принимает plaintext; PG TLS шифрует, если клиент его запросил
  (см. оговорку выше).

### Шифрованные подключения

### PostgreSQL

TLS через riffq:

```yaml
tls:
  enabled: true
  cert_file: /certs/server.crt
  key_file: /certs/server.key
  ca_file: /certs/ca.crt
```

Эквиваленты через окружение: `MDTPDB_TLS_ENABLED`, `MDTPDB_TLS_CERT`,
`MDTPDB_TLS_KEY`, `MDTPDB_TLS_CA`. Пути должны быть читаемы процессом; в
Docker монтируйте их read-only (например,
`-v /etc/mdtpdb/certs:/certs:ro`).

Клиент:

```bash
psql "host=db.example.com port=5432 dbname=main user=admin sslmode=verify-full sslrootcert=/certs/ca.crt"
```

`sslmode=require` шифрует, но не проверяет имя сервера. Лучше `verify-full` с
нормальным CA и SAN, совпадающим с хостом.

Встроенный listener теперь TLS-only. Он принимает ровно один открытый пакет —
8-байтовый PostgreSQL `SSLRequest`, отвечает `S`, завершает TLS и передаёт
расшифрованный поток в riffq на loopback. Plaintext `StartupMessage` получает
`FATAL: TLS is required` и соединение закрывается. Поэтому `sslmode=disable`
отклоняется, а `sslmode=require` и `verify-full` работают.

Это закрывает оппортунистический TLS без форка riffq. Внутренний порт riffq
слушает только loopback.

### Arrow Flight

TLS через `grpc+tls://` и тот же сертификат:

```python
from pathlib import Path
from mdtpdb_client import MdtpFlightClient

client = MdtpFlightClient(
    "grpc+tls://db.example.com:8815",
    tls_root_certs=Path("/certs/ca.crt").read_bytes(),
)
```

Plaintext `grpc://` к TLS-listener'у не проходит. Внутренний клиент PG→Flight
использует тот же CA автоматически.

### Метрики

При `tls.enabled: true` endpoint метрик отдаётся по HTTPS с тем же
сертификатом. Добавьте bearer-токен:

```yaml
metrics:
  enabled: true
  host: 127.0.0.1
  port: 9090
  token: change-me

tls:
  enabled: true
  cert_file: /certs/server.crt
  key_file: /certs/server.key
```

```bash
curl --cacert /certs/ca.crt \
  -H "Authorization: Bearer change-me" \
  https://127.0.0.1:9090/metrics
```

TLS защищает канал, токен — от других процессов на хосте или неправильно
настроенного reverse proxy. Без токена единственный контроль — loopback или
firewall. Токен задаётся через `metrics.token` или `MDTPDB_METRICS_TOKEN`.

### Mutual TLS

- Flight поддерживает mutual TLS в pyarrow (`verify_client` + root certs), но
  MDTPDB пока это не включает.
- API riffq здесь задаёт только серверный сертификат/ключ; проверка клиентских
  сертификатов в PG-listener не подключена.
- Для метрик клиентский сертификат не требуется.

### Session tokens для Flight

Login теперь возвращает JSON:

```json
{"session_id": "...", "session_token": "..."}
```

Каждая операция с сессией обязана передать оба заголовка:

```
session-id: <uuid>
session-token: <random secret>
```

Сервер проверяет токен перед `get_flight_info`, `do_get`, `do_put`, `compact`,
`cancel` и `logout`. Одного UUID больше недостаточно; запрос без токена или с
неверным токеном получает `invalid session token`.

`MdtpFlightClient` передаёт оба значения автоматически. Старые клиенты,
отправляющие только `session-id`, нужно обновить; это намеренный API-break.
Сам session token не пишется в логи, UUID по-прежнему виден в
`mdp.sessions` для мониторинга.

Для defence in depth оставьте Flight в доверенной сети/mTLS: токен тоже
bearer-credential, просто не попадает в обычные логи.

### Полный локальный пример

Сгенерируйте тестовый сертификат (в продакшене — настоящий CA):

```bash
mkdir -p /etc/mdtpdb/certs
openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
  -keyout /etc/mdtpdb/certs/server.key \
  -out /etc/mdtpdb/certs/server.crt \
  -subj '/CN=mdtpdb' \
  -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1'
chmod 600 /etc/mdtpdb/certs/server.key
```

Запустите контейнер с TLS и токеном метрик:

```bash
docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 -p 127.0.0.1:9090:9090 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD='change-me' \
  -e MDTPDB_TLS_ENABLED=1 \
  -e MDTPDB_TLS_CERT=/certs/server.crt \
  -e MDTPDB_TLS_KEY=/certs/server.key \
  -e MDTPDB_TLS_CA=/certs/server.crt \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -e MDTPDB_METRICS_TOKEN='change-metrics-token' \
  -v /etc/mdtpdb/certs:/certs:ro \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest
```

Ключ должен быть читаем UID контейнера (`10001`). Лучше read-only mount и
`chown 10001:10001`/права группы, чем world-readable.

Подключение:

```bash
psql "host=127.0.0.1 port=55432 dbname=main user=admin \
      sslmode=verify-full sslrootcert=/etc/mdtpdb/certs/server.crt"

curl --cacert /etc/mdtpdb/certs/server.crt \
  -H "Authorization: Bearer change-metrics-token" \
  https://127.0.0.1:9090/metrics
```

```python
from pathlib import Path
from mdtpdb_client import MdtpFlightClient

client = MdtpFlightClient(
    "grpc+tls://127.0.0.1:8815",
    tls_root_certs=Path("/etc/mdtpdb/certs/server.crt").read_bytes(),
)
client.login(user="admin", password="change-me", database="main")
print(client.query("select 42"))
client.logout()
```

### Чек-лист развёртывания

- Задайте `MDTPDB_USER` и сильный `MDTPDB_PASSWORD`; не оставляйте каталог
  пользователей пустым на доступной сети.
- Не используйте Compose-пару `admin`/`secret` вне локальной разработки.
- Закройте firewall'ом `5432`, `8815`, `9090`; TLS встроен во все три listener'а.
- Задайте `metrics.token` и слушайте метрики на `127.0.0.1`.
- Используйте `sslmode=verify-full` для PG и `grpc+tls` с CA для Flight.
- Храните сертификаты вне образа (read-only mount) и ротируйте их.
- Уменьшите детализацию SQL-логов или редактируйте значения.
- Добавьте rate limiting; lockout для логина в MDTPDB пока нет.

### Рекомендуемые следующие шаги

1. Токен метрик по умолчанию, если bind не loopback.
2. Rate limiting логина и statement timeout.
3. Опциональный mutual TLS для Flight и метрик.
4. Редактирование SQL-значений в INFO-логах по умолчанию.

## Приложение: термины

| Термин | Значение |
|---|---|
| каталог | база метаданных (DuckDB, `metadata_db`) |
| сессия | процесс с DuckDB-файлом сессии, обслуживающий пользователя |
| постоянная таблица | запись каталога + папка parquet |
| DML job | проверенный permanent DML, отслеживаемый по `operation_id` |
| DML WAL | бинарный durable ingress log v2, `data/dml.wal` |
| query progress | best-effort процент DuckDB `query_progress()` для running-запроса |
| временная таблица | таблица в DuckDB-файле сессии (CTAS), вне каталога; переживает приостановку |
| снапшот | актуальный граф `Metadata`, который хранит процесс сервиса метаданных |
| слот | сегмент shared memory (8 МБ) для одного Arrow-батча |
| oid | глобальный id объекта; `id` — локальный в пределах типа |
