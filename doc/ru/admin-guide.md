# Руководство администратора

Краткая русская версия. Полное руководство:
[Administrator guide](../admin-guide.md).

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
  -e MDTPDB_SUPERUSER=1 \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -e MDTPDB_METRICS_TOKEN='change-me-too' \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:0.1.10
```

Обязательно:

- `--shm-size=1g` или больше (иначе вторая сессия падает);
- named volume для `/app/data`;
- сильный пароль;
- TLS, если сервер доступен не только с localhost;
- firewall на PG/Flight, metrics — только loopback или с токеном.

## Первый запуск

`MDTPDB_USER` и `MDTPDB_PASSWORD` создают первого пользователя на пустом
каталоге. `MDTPDB_SUPERUSER=1` делает его суперпользователем. При рестарте
пароль существующего пользователя обновляется.

SQL-команды управления пользователями:

```sql
CREATE USER alice WITH PASSWORD 'initial-password';
CREATE USER alice WITH PASSWORD 'initial-password' SUPERUSER;

ALTER USER current_user WITH PASSWORD 'new-password';
ALTER USER alice WITH PASSWORD 'reset-password';  -- superuser
```

Новый пользователь и bootstrap-администратор должны сменить начальный пароль
при первом входе. До этого все запросы, кроме смены пароля, возвращают
`28000`. Пароль хранится как PBKDF2-хеш, в логах маскируется. У нового
пользователя нет прав по умолчанию.

Создайте базу:

```sql
CREATE DATABASE demo;
```

## Импорт файла DuckDB

Отдельный файл `.duckdb` можно импортировать в новую базу каталога. Файл
должен быть доступен процессу сервера (смонтируйте его только для чтения или
скопируйте в volume), импорт выполняет только суперпользователь:

```sql
SELECT mdtpdb_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

Импорт создаёт `data/<name>`, копирует все обычные таблицы из всех
пользовательских схем в parquet, преобразует схему DuckDB `main` в `public`
и регистрирует таблицы в каталоге. View, индексы, ограничения и
последовательности не импортируются. Существующая база не перезаписывается;
для повторного импорта задайте новое имя.

Функция возвращает `database`, `schemas`, `tables`, `rows`, `views_skipped`
и `location`. Импортированные объекты подчиняются обычным правилам
`GRANT`/`REVOKE`; автоматические гранты не создаются, если не настроены
default privileges. Подробнее — [Импорт базы DuckDB](import-duckdb.md).

## Права

```sql
GRANT SELECT ON TABLE demo.public.sales TO alice;
GRANT INSERT ON TABLE demo.public.sales TO alice;
GRANT CREATE ON SCHEMA public TO alice;
GRANT CONNECT ON DATABASE demo TO alice;
```

Проверка:

```sql
SELECT * FROM mdtpdb.privileges;
SELECT * FROM mdtpdb.default_privileges;
```

Значения прав: `SELECT`, `INSERT`, `CREATE`, `DELETE`, `CONNECT`, `ALL`.
Право на базу/схему действует на вложенные объекты.

## Роли

Роли без входа группируют права; назначает их суперпользователь:

```sql
CREATE ROLE analysts;
GRANT analysts TO alice;
GRANT SELECT ON TABLE demo.public.sales TO analysts;
REVOKE analysts FROM alice;
DROP ROLE analysts;
```

Членство наследуется пользователем. `mdtpdb.roles`, `mdtpdb.privileges` и
`mdtpdb.default_privileges` показывают роли и гранты (только суперпользователь).
Подробнее — [Роли](roles.md).

## Ресурсы и сессии

```sql
SELECT * FROM mdtpdb.resources;
SELECT * FROM mdtpdb.sessions;
SELECT * FROM mdtpdb.active_queries ORDER BY cpu_seconds DESC;
```

Лимиты:

```sql
SET mdtpdb_memory_limit = '2GB';
SET mdtpdb_threads = 4;
```

Отмена и завершение:

```sql
SELECT mdtpdb_cancel('<session_id>');
KILL '<session_id>';
```

`53300` — превышен `max_sessions`; `42501` — нет прав; `57014` — запрос
отменён. Текущую сессию убить нельзя (`55000`).

## Мониторинг

```sql
SELECT * FROM mdtpdb.database_sizes;
SELECT * FROM mdtpdb.table_sizes;
SELECT * FROM mdtpdb.system_metrics;
SELECT * FROM mdtpdb.compaction_status;
SELECT * FROM mdtpdb.compaction_tables;
SELECT * FROM mdtpdb.compaction_runs;
SELECT * FROM mdtpdb.compaction_errors;
```

`system_metrics` показывает CPU/RAM/диск/сеть на момент запроса; на Windows
disk/network могут быть `NULL`. `compaction_files` — тяжёлый диагностический
view, не для частого опроса.

Prometheus:

```bash
curl -s -H "Authorization: Bearer change-me" http://127.0.0.1:9090/metrics
```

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
```

Ручной запуск (superuser, Flight):

```python
client.compact(database="demo", table="sales", force=True)
```

Старые файлы после слияния ждут `grace_seconds`, затем удаляются. Если
`compaction_errors` не пуст — смотрите таблицу и фазу.

## Backup

Каталог — живой DuckDB-файл. Не копируйте его обычным `cp` при работающем
сервере. Список файлов:

```sql
SELECT * FROM mdtpdb.backup_manifest;
```

Порядок:

1. Остановить сервер или снять snapshot volume.
2. Скопировать каталог и все `managed_file`.
3. Локальные external-папки копировать отдельно; S3 остаётся в S3.
4. Запустить сервер и проверить несколько таблиц.

Для Docker:

```bash
docker stop mdtpdb
docker run --rm -v mdtpdb-data:/data:ro -v /backup/mdtpdb:/backup \
  alpine sh -c 'cp -a /data/. /backup/'
docker start mdtpdb
```

Подробнее: [Backup manifest](../backup.md).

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
docker pull cap83/mdtpdb:0.1.10
docker stop mdtpdb
docker rename mdtpdb mdtpdb-old
docker run -d --name mdtpdb ... cap83/mdtpdb:0.1.10
```

При ошибке верните `mdtpdb-old` с тем же volume. Не запускайте два контейнера
на одном volume: DuckDB выставит file lock.

## Диагностика

| Симптом | Проверить | Действие |
|---|---|---|
| `53300` | `mdtpdb.resources` | закрыть сессии или поднять `max_sessions` |
| вторая сессия падает | `--shm-size` | ≥ 1 GiB |
| `Conflicting lock is held` | другой сервер на volume | остановить его |
| `42501` | `mdtpdb.privileges` | выдать `SELECT`/`INSERT`/`CREATE` |
| запрос висит | `mdtpdb.active_queries` | `mdtpdb_cancel`, затем `KILL` |
| нет места | `database_sizes`, `compaction_tables`, `df` | удалить старые таблицы, compaction |
| compaction не идёт | `compaction_status`, `compaction_errors` | проверить `enabled` и пороги |
| внешняя таблица не читается | путь/права | путь должен видеть uid 10001 |
| PG отвергает plaintext | TLS-only | `sslmode=require`/`verify-full` |

Команды:

```bash
docker logs --tail 200 mdtpdb
docker stats mdtpdb
psql "postgresql://admin:secret@127.0.0.1:55432/demo?sslmode=disable" \
     -f examples/admin_checks.sql
```

## Ограничения

- один сервер и один каталог, без горизонтального масштабирования;
- пользователи только через bootstrap/env;
- S3 — только read-only external tables;
- на Windows нет disk/network метрик;
- нет statement timeout;
- проект ранней стадии: тестируйте обновления и делайте backup.
