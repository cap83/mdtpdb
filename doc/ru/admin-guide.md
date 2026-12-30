# Руководство администратора

## Что работает

- PostgreSQL wire: `5432`, SQL-клиенты, DDL каталога;
- Arrow Flight: `8815`, загрузка, health, compact, cancel, kill;
- метрики: `127.0.0.1:9090`, `/metrics` и `/healthz`.

Родительский процесс хранит каталог `data/system.db` и запускает отдельный
DuckDB-процесс на сессию. Данные таблиц — папки parquet:

```
data/<database>/<schema>/<table>/*.parquet
```

## Запуск Docker

```bash
docker run -d --name mdtpdb \
  --restart unless-stopped \
  --shm-size=1g \
  -p 55432:5432 -p 58815:8815 -p 127.0.0.1:9090:9090 \
  -e MDTPDB_USER=admin \
  -e MDTPDB_PASSWORD='change-me' \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -e MDTPDB_METRICS_TOKEN='change-me-too' \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest
```

Обязательно:

- `--shm-size=1g` или больше (иначе вторая сессия падает);
- named volume для `/app/data`;
- сильный пароль;
- TLS, если сервер доступен не только с localhost;
- firewall на PG/Flight, metrics — только loopback или с токеном.

## Первый запуск

`MDTPDB_USER` и `MDTPDB_PASSWORD` создают первого пользователя на пустом
каталоге; он всегда суперпользователь. Это только инициализация: если
пользователь уже существует, bootstrap-пароль игнорируется и меняется только
явным `ALTER USER`. Обычных пользователей создавайте через `CREATE USER`;
по умолчанию у них нет прав.

SQL-команды управления пользователями:

```sql
CREATE USER alice WITH PASSWORD 'initial-password';
CREATE USER alice WITH PASSWORD 'initial-password' SUPERUSER;

ALTER USER current_user WITH PASSWORD 'new-password';
ALTER USER alice WITH PASSWORD 'reset-password';  -- superuser
DROP USER alice;                                  -- после REASSIGN OWNED, если нужен
```

Новый пользователь и bootstrap-администратор должны сменить начальный пароль
при первом входе. До этого все запросы, кроме смены пароля, возвращают
`28000`. Пароль хранится как PBKDF2-хеш, в логах маскируется. У нового
пользователя нет прав по умолчанию.

### Если единственный суперпользователь забыл пароль

`MDTPDB_USER`/`MDTPDB_PASSWORD` действуют только при инициализации и не
сбрасывают пароль существующего аккаунта.

Если другой суперпользователь ещё может войти, используйте его:

```sql
ALTER USER admin WITH PASSWORD 'new-strong-password';
```

Если забыт единственный суперпользователь, остановите MDTPDB и сбросьте
пароль offline. Сервер должен быть остановлен: DuckDB не разрешает второго
писателя.

```bash
# 1. Остановите сервер/контейнер.
docker stop mdtpdb

# 2. Сначала сделайте резервную копию каталога.
docker run --rm -v mdtpdb-data:/data alpine \
  cp /data/system.db /data/system.db.bak

# 3. Сбросьте пароль из того же образа; пароль запрашивается интерактивно
#    и не попадает в history.
docker run --rm -it -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest \
  python tools/reset_password.py --catalog /app/data/system.db --user admin

# 4. Запустите сервер снова.
docker start mdtpdb
```

Для запуска из исходников:

```bash
python tools/reset_password.py --catalog data/system.db --user admin
```

Скрипт спрашивает пароль дважды, требует минимум 8 символов, меняет только
`catalog_user.password_hash`, снимает флаг первого входа и не печатает пароль.
Права и владение объектами не меняются. Если имя volume другое, замените
`mdtpdb-data`.

Создайте базу:

```sql
CREATE DATABASE demo;
```

### Конфигурация

Сервер читает YAML-файл `config/server.yaml` (или путь из `--config` /
`MDTPDB_CONFIG`). Часть параметров можно переопределить переменными
окружения; для DML, S3, TLS и metrics это штатный способ передачи секретов и
runtime-лимитов. Изменение параметров применяется после перезапуска сервера.

Полное описание каждого параметра, значений по умолчанию, допустимых значений,
переменных окружения и правил приоритета вынесено в отдельный
[справочник конфигурации](configuration-reference.md).

## Права

```sql
GRANT SELECT ON TABLE demo.public.sales TO alice;
GRANT INSERT ON TABLE demo.public.sales TO alice;
GRANT UPDATE ON TABLE demo.public.sales TO alice;
GRANT CREATE ON SCHEMA public TO alice;
GRANT CONNECT ON DATABASE demo TO alice;
```

Проверка:

```sql
SELECT * FROM mdp.privileges;
SELECT * FROM mdp.default_privileges;
SELECT * FROM mdp.dml_queue;
```

`mdp.dml_queue` (только superuser) показывает только **permanent** DML:
`operation_id`, число строк и ошибки. DML по TEMP-таблицам — native DuckDB,
выполняется синхронно и в эту очередь/`dml.wal` не попадает. Принятые
permanent-задачи
сохраняются в `data/dml.wal` до ответа `queued`; pending-задачи
восстанавливаются при старте. Лимит dispatcher’а — `dml.queue_size` /
`MDTPDB_DML_QUEUE_SIZE` (по умолчанию 10000); при переполнении новые задачи
ждут. DML workers — по одному на таблицу; `dml.max_parallel_workers` /
`MDTPDB_DML_MAX_PARALLEL_WORKERS` задаёт максимум одновременных таблиц
(по умолчанию 4). Каждый DML worker получает собственное DuckDB-соединение;
`worker_memory_mb` и `worker_threads` задают его `memory_limit` и `threads`
(по умолчанию 512 МиБ и 1; `0` отключает соответствующий лимит). Это лимиты
DuckDB, а не жёсткие лимиты процесса ОС. `dml.worker_timeout_seconds` /
`MDTPDB_DML_WORKER_TIMEOUT_SECONDS` задаёт опциональный deadline одного DML-
задания: по умолчанию 86400 секунд (24 часа); `0` отключает его для очень
больших UPDATE/DELETE. `dml.file_prefilter` / `MDTPDB_DML_FILE_PREFILTER`
(по умолчанию `true`) сначала определяет через
`read_parquet(..., filename = true)`, какие parquet-файлы совпадают с
предикатом UPDATE/DELETE, и переписывает только их; `false` возвращает полный
per-file scan. `workers.process_memory_mb`
(по умолчанию 0, отключено) задаёт опциональный per-process лимит памяти ОС для
DML, ingestion, compaction merge и SQL session workers. В Windows он
использует Job Objects; в Linux — leaf-cgroup v2 под `workers.cgroup_root`
(delegated cgroup v2 directory с доступным memory controller).
`workers.cgroup_memory_mb` (Linux, по умолчанию 0) добавляет агрегированный
`memory.max` на общий parent-cgroup всех child leaves. Без доступной cgroup
остаётся fallback на parent-death watchdog. WAL теперь бинарный v2; `dml.group_fsync` /
`MDTPDB_DML_GROUP_FSYNC` объединяет fsync нескольких enqueue в один барьер
(по умолчанию выключен). Границы группы: `group_fsync_window_ms` (5 мс),
`group_fsync_max_records` (256) и `group_fsync_max_bytes` (8 МиБ). INSERT-коалесинг по умолчанию — 64 job и окно 250 мс. `WAIT` ждёт завершения своей задачи; контракт асинхронного DML описан в SQL reference. Для
загрузки через DML используйте батчевые INSERT; штатный bulk-путь — Flight.
Flight-загрузки обслуживает supervised пул ingestion workers размером
`ingestion.worker_processes` (по умолчанию 2).

Отменить queued/running permanent DML-задачу можно по её `operation_id`:

```sql
SELECT * FROM mdp_cancel_dml('<operation_id>');
```

Отменять задачу может её владелец или суперпользователь. Queued-задача сразу
получает статус `cancelled`; running-задача кооперативно прерывается в своём
DuckDB DML worker, остаётся `running` до подтверждения прерывания и затем
завершается как `cancelled` с SQLSTATE `57014` и ошибкой `canceled by user`.
Отмена записывается в DML WAL, поэтому после рестарта задача не воспроизводится.
Staged-файлы прерванного rewrite не коммитятся и удаляются worker-путём;
целевая таблица остаётся без изменений. `mdp_cancel`/`mdp_kill` по-прежнему
относятся к обычным сессиям, а `mdp_cancel_dml` — к очереди permanent DML.

Значения прав: `SELECT`, `INSERT`, `UPDATE`, `CREATE`, `DELETE`, `CONNECT`,
`ALL`.
Право на базу/схему действует на вложенные объекты. Те же проверки фильтруют
catalog views: DBeaver/psql видят только таблицы и колонки, к которым у
подключённого пользователя есть доступ.

### Владение

У каждой database, schema, table и view есть владелец. Владелец имеет все
права на объект без отдельного `GRANT`; владение и гранты независимы.

```sql
ALTER TABLE demo.public.sales OWNER TO alice;
ALTER SCHEMA sales OWNER TO alice;
ALTER DATABASE demo OWNER TO alice;
REASSIGN OWNED BY alice TO bob;
```

- `ALTER ... OWNER`: текущий владелец или superuser; новый владелец должен
  быть существующим пользователем или ролью.
- `REASSIGN OWNED`: только superuser; переносит database, schema, table и view
  от старого владельца новому.
- Bootstrap-базы `main` и `public` принадлежат bootstrap-администратору.
- Владелец виден через `pg_class.relowner`, `pg_namespace.nspowner` и
  `pg_database.datdba`.

## Роли

Роли без входа группируют права; назначает их суперпользователь. Роль не
может входить в систему и не может быть суперпользователем.

### SQL

```sql
CREATE ROLE analysts;
CREATE ROLE auditors;

GRANT analysts TO alice;
GRANT auditors TO bob;

GRANT SELECT ON TABLE demo.public.sales TO analysts;
GRANT SELECT ON VIEW demo.public.sales_v TO analysts;

REVOKE SELECT ON TABLE demo.public.sales FROM analysts;
REVOKE analysts FROM alice;

DROP ROLE auditors;
DROP ROLE IF EXISTS analysts;
```

Пользователь может состоять в нескольких ролях; действующие права — объединение
его собственных грантов и грантов всех назначенных ролей.

### Что наследуется

- гранты `SELECT`, `INSERT`, `UPDATE`, `CREATE`, `DELETE`, `CONNECT` на базы,
  схемы, таблицы и view;
- default privileges, где получателем указана роль (для будущих объектов
  владельца);
- членство в роли применяется сразу после обновления снимка каталога; новые
  сессии видят его всегда.

Системные view для проверки (только суперпользователь):

```sql
SELECT * FROM mdp.roles;
SELECT * FROM mdp.privileges WHERE grantee_type = 'role';
SELECT * FROM mdp.default_privileges WHERE grantee_type = 'role';
```

### Ограничения

- роли не входят в систему и не имеют пароля;
- роли не могут быть суперпользователями;
- вложенное членство (`GRANT role1 TO role2`) не поддерживается; роли
  назначаются только пользователям;
- `SET ROLE` не поддерживается;
- удаление роли удаляет её членства и все её гранты;
- только суперпользователь может выполнять `CREATE ROLE`, `DROP ROLE`,
  `GRANT <role> TO`, `REVOKE <role> FROM` и выдавать объектные права роли.

### Ошибки

| SQLSTATE | Значение |
|---|---|
| `42501` | вызывающий не суперпользователь |
| `42710` | роль или пользователь с таким именем уже существует |
| `42704` | роль или пользователь не существует |

### Пример: аналитики только для чтения

```sql
CREATE USER alice WITH PASSWORD 'initial1';
-- при первом входе alice меняет пароль:
-- ALTER USER current_user WITH PASSWORD 'new-password';

CREATE ROLE analysts;
GRANT analysts TO alice;
GRANT SELECT ON TABLE demo.public.sales TO analysts;

-- alice может читать sales без прямого гранта на таблицу.
```

Готовый SQL-пример: [`examples/roles.sql`](../../examples/roles.sql).

### Сквозной пример

Это кратчайший полный сценарий администратора; он покрыт тестом
[`tests/integration_sql/test_admin_guide_flow.py`](../../tests/integration_sql/test_admin_guide_flow.py).
Пароль должен содержать не менее 8 символов.

```sql
-- Под bootstrap-администратором.
CREATE DATABASE demo;
```

Подключитесь к `demo`, затем:

```sql
-- Две обычные таблицы и одна общая.
CREATE TABLE public.orders AS
SELECT * FROM (VALUES (1, 10.50), (2, 20.00)) AS t(id, amount);

CREATE TABLE public.customers AS
SELECT * FROM (VALUES (1, 'Alice'), (2, 'Bob')) AS t(id, name);

CREATE TABLE public.reports AS
SELECT * FROM (VALUES (1, 30.50)) AS t(id, total);

-- Обычные пользователи; прав пока нет.
CREATE USER alice WITH PASSWORD 'initial1';
CREATE USER bob WITH PASSWORD 'initial1';

-- Личные SELECT-гранты.
GRANT SELECT ON TABLE public.orders TO alice;
GRANT SELECT ON TABLE public.customers TO bob;

-- Non-login роль с общим грантом.
CREATE ROLE analysts;
GRANT analysts TO alice;
GRANT analysts TO bob;
GRANT SELECT ON TABLE public.reports TO analysts;
```

Каждый новый пользователь меняет свой пароль при первом входе:

```sql
ALTER USER current_user WITH PASSWORD 'AlicePass2!';
```

Ожидаемый доступ:

- `alice`: `orders` и `reports`; `customers` возвращает `42501`;
- `bob`: `customers` и `reports`; `orders` возвращает `42501`.

Чтобы забрать общий доступ у Alice:

```sql
REVOKE analysts FROM alice;
```

После этого новая сессия Alice не сможет читать `reports`.


## Ресурсы и сессии

```sql
SELECT * FROM mdp.resources;
SELECT * FROM mdp.sessions;
SELECT * FROM mdp.active_queries ORDER BY cpu_seconds DESC;
```

`progress_percent` в `mdp.active_queries` — оценка прогресса DuckDB (0–100;
`NULL`, если DuckDB не может её дать). `cpu_percent` считается относительно
одного ядра и может быть больше 100.

`waiting_for_client` становится true, когда worker сессии заблокирован из-за
того, что клиент не вычитывает батчи результата; `waiting_for_client_seconds`
показывает длительность ожидания. Долгое ожидание при неизменном прогрессе
указывает на suspended portal/result stream:

```sql
SELECT session_id, user_name, query, waiting_for_client_seconds
FROM mdp.active_queries
WHERE waiting_for_client
ORDER BY waiting_for_client_seconds DESC;
```

Помимо SQL-сессий, `mdp.active_queries` включает выполняющиеся permanent
DML-задачи: у таких строк `client = 'dml-worker'`, заполнены `operation_id`,
`kind`, `table_name` и `query`, а `session_id` равно `NULL`. Очередь и
завершённые задачи смотрите в `mdp.dml_queue`.

Лимиты:

```sql
SET mdp_memory_limit = '2GB';
SET mdp_threads = 4;
```

Отмена и завершение:

```sql
SELECT mdp_cancel('<session_id>');
KILL '<session_id>';
```

`53300` — превышен `max_sessions` или `max_sessions_per_user`; `42501` — нет
прав; `57014` — запрос отменён. Текущую сессию убить нельзя (`55000`).

Кнопка Cancel в DBeaver/JDBC отправляет PostgreSQL `CancelRequest`. MDTPDB
обрабатывает его и в plaintext-, и в TLS-режиме: запрос отменяется, а сессия
остаётся подключённой.

`sessions.max_sessions_per_user` (по умолчанию 0, отключено) ограничивает
число одновременных сессий одного пользователя; `53300` при превышении.

`sessions.max_active_operations` (по умолчанию 0, отключено) — общий FIFO-лимит
одновременных тяжёлых операций: interactive queries, DML execution, ingestion
streams и compaction merge batches. Операции сверх лимита ждут в очереди, а не
запускаются параллельно.

cgroup/DuckDB-лимиты и admission-очередь управляют только процессами MDTPDB.
Для production запускайте сервер на выделенном хосте/VM с зарезервированными
CPU и RAM. Если хост общий, ограничьте сторонние сервисы через systemd
slices/cgroups и оставьте запас для ядра, координатора, compaction и page
cache; иначе OOM-kill и троттлинг возможны даже при включённых лимитах MDTPDB.

Если антивирус/EDR сканирует файлы в реальном времени, исключите доверенные
каталоги установки, данных, WAL, сессий и внешних parquet (а также дерево
worker-процессов, если продукт это поддерживает). Не отключайте защиту
глобально: сканирование больших parquet-файлов может вызывать задержки,
блокировки и сбои compaction/ingestion.

### Ограничение памяти worker-процессов

`workers.process_memory_mb` и `workers.cgroup_memory_mb` работают через Linux
cgroup v2; на Windows per-process лимит использует Job Objects. Пошаговое
включение, требования к delegation, примеры для systemd и Docker, проверка и
поведение при OOM — в [руководстве по cgroup v2](cgroup-administration.md).

## Мониторинг

```sql
SELECT * FROM mdp.database_sizes;
SELECT * FROM mdp.table_sizes;
SELECT * FROM mdp.system_metrics;
SELECT * FROM mdp.compaction_status;
SELECT * FROM mdp.compaction_tables;
SELECT * FROM mdp.compaction_runs;
SELECT * FROM mdp.compaction_errors;
```

`system_metrics` показывает CPU/RAM/диск/сеть на момент запроса; на Windows
disk/network могут быть `NULL`. `compaction_files` — тяжёлый диагностический
view, не для частого опроса.

Prometheus:

```bash
curl -s -H "Authorization: Bearer change-me" http://127.0.0.1:9090/metrics
```

## Формат DML WAL

`data/dml.wal` — бинарный append-only журнал v2. Каждый кадр имеет заголовок
(`magic`, версия, тип, flags, длина payload, CRC32) и компактный payload.
`enqueue` содержит operation id, target, пользователя, SQL и время постановки;
`done` — статус, число строк и ошибку. Старый JSONL не читается: перед
обновлением старый WAL нужно убрать или архивировать.

`dml.group_fsync: true` (или `MDTPDB_DML_GROUP_FSYNC=1`) объединяет fsync
нескольких enqueue в один барьер. По умолчанию выключен.

## Аварийный сброс DML WAL

Если очередь DML «отравлена» или WAL нужно abandon’ить, суперпользователь
может явно сбросить его:

```sql
SELECT * FROM mdp_dml_wal_reset('RESET');
```

Операция перестаёт принимать новые permanent DML, ждёт завершения активной
задачи, отменяет ожидающие задачи (`55000`), архивирует старый WAL в
`data/dml.wal.reset-<timestamp>-<suffix>` и создаёт новый пустой WAL.
Литерал `'RESET'` обязателен; команда доступна только суперпользователю.

Если WAL повреждён настолько, что сервер не стартует, остановите контейнер и
уберите `data/dml.wal` в сторону до повторного запуска. Не делайте это на
работающем сервере.

## Compaction

Настройки в `config/server.yaml`:

```yaml
compaction:
  enabled: true
  interval_seconds: 60
  min_file_size_mb: 32
  min_files: 4
  target_file_size_mb: 128
  grace_seconds: 300
  max_run_seconds: 120
  max_batch_seconds: 30
  merge_memory_mb: 512
  merge_threads: 1
  defer_if_dml_pending: true

parquet:
  compression: snappy

dml:
  queue_size: 10000
  insert_batch_jobs: 64
  insert_batch_wait_ms: 250
  max_parallel_workers: 4
  worker_memory_mb: 512
  worker_threads: 1
  group_fsync: false
  group_fsync_window_ms: 5
  group_fsync_max_records: 256
  group_fsync_max_bytes: 8388608

ingestion:
  worker_processes: 2

workers:
  process_memory_mb: 0
  cgroup_root: ""
  cgroup_memory_mb: 0
```

Ручной запуск (superuser, Flight):

```python
client.compact(database="demo", table="sales", force=True)
```

Старые файлы после слияния ждут `grace_seconds`, затем удаляются. Один run
останавливается перед следующей таблицей/батчем после `max_run_seconds`;
один merge прерывается после `max_batch_seconds`. Отдельный merge-worker
применяет к своему DuckDB-соединению `merge_memory_mb` и `merge_threads`
(по умолчанию 512 МиБ и 1; `0` отключает соответствующий лимит). Завершённые батчи
коммитятся, незавершённые остаются на следующий запуск. `0` отключает
соответствующий лимит. При `defer_if_dml_pending: true` background compaction
останавливается перед следующей таблицей/батчем, пока permanent DML стоит в
очереди или выполняется; run получает статус `deferred`. Ручной compact при
этом всё равно запускается. Непрерывная запись может откладывать compaction
бесконечно; смотрите `deferred_runs` и `last_defer_reason` в
`mdp.compaction_status`. Если `compaction_errors` не пуст — смотрите таблицу
и фазу.

## Backup

Каталог — живой DuckDB-файл. Не копируйте его обычным `cp` при работающем
сервере. Список файлов:

```sql
SELECT * FROM mdp.backup_manifest;
```

Порядок:

1. Остановить сервер или снять snapshot volume.
2. Скопировать каталог, `dml.wal` (если есть) и все `managed_file`, включая
   файлы партиций.
3. Локальные external-папки копировать отдельно; S3 остаётся в S3.
4. При restore удалить `data/metadata_service.state.json` и старый `dml.wal`,
   если он не восстанавливается.
5. Запустить сервер и проверить несколько таблиц, включая партиционную.
   RPO равен интервалу между backup; RTO измеряется restore drill — подробнее
   в [Манифест бэкапа](backup.md).

Для Docker:

```bash
docker stop mdtpdb
docker run --rm -v mdtpdb-data:/data:ro -v /backup/mdtpdb:/backup \
  alpine sh -c 'cp -a /data/. /backup/'
docker start mdtpdb
```

Подробнее: [Манифест бэкапа](backup.md).

## TLS и сеть

PostgreSQL-порт работает **только с TLS**; plaintext получает
`FATAL: TLS is required`.

```yaml
tls:
  enabled: true
  cert_file: /certs/server.crt
  key_file: /certs/server.key
  ca_file: /certs/ca.crt
```

Клиент:

```bash
psql "host=db.example.com port=55432 dbname=demo user=admin \
      sslmode=verify-full sslrootcert=/certs/ca.crt"
```

Flight: `grpc+tls://` + CA. Metrics: HTTPS при включённом TLS + bearer token.
Не публикуйте `admin`/`secret` и не открывайте Flight без TLS в недоверенную
сеть.

## Обновление

```bash
docker pull cap83/mdtpdb:latest
docker stop mdtpdb
docker rename mdtpdb mdtpdb-old
docker run -d --name mdtpdb ... cap83/mdtpdb:latest
```

При ошибке верните `mdtpdb-old` с тем же volume. Не запускайте два контейнера
на одном volume: DuckDB выставит file lock.

## Диагностика

| Симптом | Проверить | Действие |
|---|---|---|
| `53300` | `mdp.resources` | закрыть сессии или поднять `max_sessions` |
| вторая сессия падает | `--shm-size` | ≥ 1 GiB |
| `Conflicting lock is held` | другой сервер на volume | остановить его |
| `42501` | `mdp.privileges` | выдать `SELECT`/`INSERT`/`CREATE` |
| запрос висит | `mdp.active_queries` | `mdp_cancel`, затем `KILL` |
| нет места | `database_sizes`, `compaction_tables`, `df` | удалить старые таблицы, compaction |
| compaction не идёт | `compaction_status`, `compaction_errors` | проверить `enabled` и пороги |
| внешняя таблица не читается | путь/права | путь должен видеть uid 10001 |
| PG отвергает plaintext | TLS-only | `sslmode=require`/`verify-full` |
| упал service-процесс | в логе `exited unexpectedly; restarting` | координатор перезапускает supervised-процесс; если он падает снова, смотрите лог и перезапустите сервер |

Catalog, metadata, gateway и data-worker процессы supervised. Перезапуск
catalog переподключает RPC-клиенты, обновляет mirror координатора и заново
подключает DML scheduler; перезапуск metadata service восстанавливает
сохранённый snapshot из `metadata_service.state.json` рядом с `system.db`. Не
редактируйте catalog и state-файлы вручную при работающем сервере.

Команды:

```bash
docker logs --tail 200 mdtpdb
docker stats mdtpdb
psql "postgresql://admin:secret@127.0.0.1:55432/demo?sslmode=disable" \
     -f examples/admin_checks.sql
```

## Ограничения

- `psql` и JDBC/pgJDBC — обязательные тестовые клиенты; DBeaver — единственный
  тестируемый GUI/SQL-интерфейс. Остальные GUI-инструменты не тестируются.
- один сервер и один каталог, без горизонтального масштабирования;
- роли non-login; вложенное членство ролей и `SET ROLE` не поддерживаются;
- S3 — только read-only external tables;
- на Windows нет disk/network метрик;
- нет statement timeout;
- проект в статусе beta до 1.0: тестируйте обновления и делайте backup.
