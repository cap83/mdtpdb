# Манифест бэкапа

MDTPDB — аналитический сервер: исходные данные обычно восстановимы из
upstream-систем. Бэкап опционален и выполняется на уровне файлов, а не заменяет
пайплайны источников.

Движок отдаёт точный список файлов:

```sql
SELECT * FROM mdp.backup_manifest;
```

Это read-only манифест; MDTPDB ничего не копирует.

## Колонки манифеста

| Колонка | Значение |
|---|---|
| `kind` | `catalog`, `catalog_wal`, `dml_wal`, `managed_file` или `external_table` |
| `database` | имя базы каталога |
| `schema_name` | схема |
| `table_name` | таблица |
| `path` | путь к файлу или внешний URI |
| `folder` | родительская папка / внешний префикс |
| `size_bytes` | размер файла (0, если неизвестен) |
| `external` | true для внешних таблиц |
| `file_exists` | существует ли локальный файл; `NULL` для remote URI |
| `snapshot_version` | версия снимка каталога |

Пример:

```
kind           database schema table  path
catalog                                      /app/data/system.db
managed_file   demo     public sales  /app/data/demo/public/sales/part-....parquet
managed_file   demo     public sales  /app/data/demo/public/sales/part-....parquet
external_table demo     public taxi   s3://my-bucket/taxi/
```

Функция требует суперпользователя. Для партиционных таблиц в манифест входят
все файлы из активных partition manifest. В манифест не входят временные БД
сессий (`temp_root/sessions`), конфигурация и сертификаты.

## Что копировать

1. `catalog` и, если есть, `catalog_wal` и `dml_wal`.
2. Все `managed_file`, включая файлы партиций.
3. `external_table` — информационно: локальную внешнюю папку можно копировать
   отдельно; S3 остаётся в S3 и MDTPDB его не копирует.

У внешних таблиц нет managed-манифеста файлов. Копировать ли их папку, решает
владелец данных; каталог это не отслеживает.

## Бэкап только метаданных с работающего сервера

Каталог можно скопировать в отдельный DuckDB-файл, не останавливая сервер.
Родительский процесс выполняет `COPY FROM DATABASE` под блокировкой каталога,
поэтому копирование живого `.db`/WAL не требуется.

Подключитесь через `psql` и вызовите SQL-функцию:

```bash
psql "postgresql://admin:secret@127.0.0.1:5432/main" \
  -c "SELECT * FROM mdp_backup_metadata('/backups/mdtpdb-metadata-2026-12-07.duckdb');"
```

Путь указывается на **сервере или в контейнере**. В Docker смонтируйте каталог
для бэкапов и используйте опубликованный PostgreSQL-порт:

```bash
docker run ... -v /srv/mdtpdb-backups:/backups cap83/mdtpdb:latest

psql "postgresql://admin:secret@127.0.0.1:55432/main" \
  -c "SELECT * FROM mdp_backup_metadata('/backups/mdtpdb-metadata-2026-12-07.duckdb');"
```

`tools/backup_metadata.py` — необязательный Flight-клиент для той же операции;
для PostgreSQL-сценария он не нужен.

При настроенных пользователях функция доступна только суперпользователю. Она
возвращает одну строку: `path`, `size_bytes`, `source_database`,
`snapshot_version`. Полученный файл — обычный каталог DuckDB, в котором есть:

- базы, схемы, таблицы и колонки;
- пути таблиц и manifest файлов;
- view и функции;
- пользователи и хеши паролей;
- роли, членство и гранты;
- default privileges;
- версия схемы каталога.

В нём **нет** parquet-данных таблиц, объектов S3, TLS-сертификатов и
`config/server.yaml`.

SQL-функция возвращает путь на сервере, размер, имя исходной базы и версию
snapshot. Если целевой файл уже существует, она откажется его перезаписывать.

> **Замечание о DuckDB 2.0:** новый файл базы данных, созданный DuckDB 2.0
> (включая новую цель metadata backup), использует storage version 69 и не
> открывается DuckDB 1.5. Существующие catalog-файлы, созданные DuckDB 1.5,
> остаются читаемыми для 1.5, если их явно не переводить в новый формат;
> восстанавливайте backup той же версией MDTPDB/DuckDB.

## Восстановление после полной потери сервера

1. Остановить MDTPDB.
2. Восстановить managed parquet-файлы из файлового бэкапа по путям, записанным
   в каталоге; внешние данные/S3 восстановить отдельно.
3. Положить metadata backup в настроенный путь `metadata_db`
   (`data/system.db` по умолчанию).
4. Удалить старый `system.db.wal`, если он остался, чтобы не смешать его с
   восстановленным каталогом. Если `dml.wal` не восстанавливался из backup,
   удалить и его; если восстанавливался — не смешивать с другим WAL.
5. Удалить `data/metadata_service.state.json`: это производный кеш read model,
   после restore он должен быть перестроен из каталога.
6. Запустить ту же версию MDTPDB/DuckDB и проверить пользователей, гранты и
   таблицы. Для формальной проверки используйте
   `tests/integration_sql/test_live_topics.py::test_backup_metadata_and_manifest_restore_drill`.

```bash
# контейнер остановлен
docker cp /backups/mdtpdb-metadata-2026-12-07.duckdb \
  mdtpdb:/app/data/system.db
docker exec -u root mdtpdb chown 10001:10001 /app/data/system.db
docker start mdtpdb
```

В восстановленном файле уже есть пользователи и права; дополнительные `GRANT`
не нужны. Сохраняйте те же пути к данным: `location` в каталоге не
переписывается при восстановлении в другой путь.

Если в окружении контейнера заданы `MDTPDB_USER`/`MDTPDB_PASSWORD` после
восстановления, для уже существующих в каталоге пользователей они
игнорируются. При необходимости смените пароль явно через `ALTER USER`.

**Про консистентность.** Метаданные — это только точка во времени. Для полного
бэкапа снимайте metadata snapshot и файловый бэкап parquet одновременно либо
останавливайте сервер и копируйте весь том данных. Если compaction удалит
старые файлы между бэкапами, восстановленный каталог может ссылаться на уже
удалённые файлы.

## Консистентный бэкап

Каталог — живой DuckDB-файл, а compaction может удалять parquet после grace
period. Обычный `cp` при работающем сервере не даёт консистентный бэкап.

Рекомендуется:

1. Остановить сервер (или сделать snapshot файловой системы/тома).
2. Скопировать файлы манифеста с остановленного тома.
3. Запустить сервер и проверить несколько таблиц.

Online-режим:

1. Прочитать `mdp.backup_manifest` и запомнить `snapshot_version`.
2. Скопировать файлы и снова прочитать манифест.
3. Если `snapshot_version` изменился — повторить.
4. Сам каталог копировать snapshot'ом тома, а не `cp` открытого DuckDB-файла.

В Docker пути манифеста — контейнерные (`/app/data/...`). Том обычно смонтирован
в `/app/data`; копируйте через том или временный контейнер, а не по
предполагаемому host-пути Docker.

```bash
docker run --rm \
  -v mdtpdb-data:/data:ro \
  -v /backup/mdtpdb:/backup \
  alpine sh -c 'cp -a /data/. /backup/'
```

## RPO и RTO

Для single-node без репликации (PITR не поддерживается):

- **RPO backup** равен интервалу между успешными backup-копиями. Рекомендуемое
  расписание — не реже раза в сутки; для критичных данных чаще.
- **RPO acknowledged writes** при process crash — 0 после успешного
  `commit + CHECKPOINT` (на POSIX также fsync файла/каталога) и fsync parquet.
  Power-loss гарантия зависит от ФС/диска; на Windows `CHECKPOINT` выполняется,
  но явный fsync файла каталога недоступен из-за эксклюзивного handle DuckDB.
- **RTO** — время копирования parquet + metadata backup, запуска сервера и
  проверки таблиц. Фиксированного SLA нет; измеряйте его restore drill на
  целевом объёме данных.

### Point-in-time recovery не поддерживается

MDTPDB не поддерживает point-in-time recovery (PITR), и PITR не планируется.
Постоянные табличные изменения хранятся в parquet-файлах вне transaction log;
DML WAL — это очередь операций, а PostgreSQL-команды транзакций принимаются
только для совместимости клиентов. Backup восстанавливает metadata и managed
файлы на момент их снятия, но не на произвольную временную метку.

Backup не заменяет upstream-данные. Для проверки целостности после копирования:

```sql
SELECT kind, path
FROM mdp.backup_manifest
WHERE kind <> 'external_table' AND file_exists IS DISTINCT FROM true;
```

Для online-бэкапа дополнительно сравните `snapshot_version` до и после
копирования; при изменении повторите копирование.

## Восстановление

1. Остановить MDTPDB.
2. Вернуть catalog и parquet-файлы на **те же пути**, что в манифесте.
3. Удалить старый `data/metadata_service.state.json` и, если `dml.wal` не
   восстанавливается, старый `dml.wal`.
4. Использовать ту же версию DuckDB; формат каталога версионно-зависим.
5. Запустить сервер и выполнить `SELECT count(*)` по нескольким таблицам,
   включая партиционную.

S3-внешние таблицы восстанавливать в MDTPDB не нужно: их записи каталога
указывают на существующий URI.

### Откат после обновления схемы каталога

При обновлении каталога схемы 3 → 4 сервер автоматически создаёт
standalone-копию только каталога (`.schema3-backup-*.bak`). Для отката на
более старую версию со схемой 3 нужна **полная резервная копия, снятая до обновления**
(каталог, `dml.wal`, parquet). In-place downgrade не поддерживается; подробная
политика и порядок действий — в [versioning.md](versioning.md). После
восстановления удалите `data/metadata_service.state.json`.

## Полный backup: metadata + data snapshot

Помимо read-only манифеста, сервер умеет снимать согласованный полный backup:
metadata backup каталога и hardlink-снимки managed-папок. Для бэкапа одной
базы используйте SQL-команду:

```sql
SELECT *
FROM mdp_full_backup('/backups/mdtpdb-metadata.duckdb', 'demo', 86400);
```

`database` обязателен: в metadata backup остаётся только выбранная база (её
schemas, tables, columns, partitions, views, functions и связанные grants), а
users/roles остаются глобальными. После restore на сервере будет только эта
база. Результат содержит `metadata_path`, `restore_manifest_path`,
`catalog_version`, `snapshot_count` и `snapshot_ids`.

Внутренний серверный API:

```python
backup = server.begin_backup(
    "/backups/mdtpdb-metadata.duckdb",
    database="demo",
    ttl_seconds=86400,
    user="admin",
)
```

`begin_backup`:

1. ставит DML на паузу и ждёт завершения активных DML-задач;
2. берёт reader lease на версию каталога;
3. делает metadata backup и фиксирует точную `snapshot_version`;
4. снимает hardlink-снимки локальных managed-папок;
5. возвращает список snapshot'ов и путь к restore manifest.

В снимок попадают каталоги локальных database и managed table folders,
расположенные вне этих каталогов. Внешние/S3-таблицы не копируются. Скрытые
staging/temp-файлы (`.ingest-staging`, `.tmp` и т.п.) пропускаются.

`begin_backup` не включает `dml.wal` и очередь DML: backup фиксирует
зафиксированное (committed) состояние. DML pause ждёт активные задачи, но
ingestion/compaction/DDL не останавливает; reader lease не даёт удалить или
переместить файлы, на которые ссылается metadata backup, но новые файлы могут
попасть в папку-снимок как лишние.

Каждый snapshot создаётся в состоянии `active`. После успешного копирования
его нужно пометить `finish_snapshot` (запускает TTL) и/или удалить
`delete_snapshot`.

### Restore manifest и восстановление на другом сервере

`begin_backup` пишет рядом с metadata backup файл
`<metadata>.restore.json`. Он содержит старые пути данных, пути к снимкам и
метаданные версии каталога.

Если на новом сервере доступны **те же пути**, metadata backup можно положить
как `metadata_db` и скопировать snapshot-папки на старые пути — править
метаданные не нужно.

Если пути другие, используйте офлайн-скрипт:

```bash
python tools/restore_backup.py \
  --manifest /backup/mdtpdb-metadata.duckdb.restore.json \
  --metadata-backup /backup/mdtpdb-metadata.duckdb \
  --destination /old/data/main=/new/data/main \
  --metadata-out /new/data/system.db
```

`--metadata-backup` нужен, если metadata backup был скопирован в другой путь
(например, на другой сервер): manifest хранит старый абсолютный путь. Скрипт
также понимает `source_aliases` из manifest, поэтому относительные пути вида
`data/main`, записанные в каталоге, корректно переписываются даже когда
исходный `cwd` недоступен на машине восстановления.

Скрипт:

- копирует snapshot-папки в новые пути;
- копирует metadata backup и переписывает `catalog_database.location` и
  `catalog_table.location`;
- не открывает исходный metadata backup на запись;
- требует, чтобы все snapshot sources были закрыты `--destination`;
- отказывается работать, если в каталоге остались незавершённые move intents.

Если snapshot-папки были заранее перенесены в другое место, укажите их
локальные пути через `--snapshot-from OLD_SNAPSHOT=LOCAL_SNAPSHOT`. Если данные
уже скопированы вручную, используйте `--no-copy`.

Скрипт не меняет `catalog_change_log` и не переписывает внешние таблицы вне
mapped roots; их нужно проверить отдельно. Перед запуском сервер должен быть
остановлен.

После восстановления запустите сервер с `metadata_db`, указывающим на
`metadata-out` (или положите его в штатный `data/system.db`), и удалите
производный `data/metadata_service.state.json`. Для full backup `dml.wal` и
очередь DML не переносятся: backup фиксирует committed state.

## Чего нет в манифесте

- `temp_root/sessions` (временные БД сессий) и `temp_root/workers` (spill воркеров);
- `data/metadata_service.state.json` (производный кэш read model; после restore
  перестраивается из каталога);
- TLS-сертификаты, S3-креды и `config/server.yaml`;
- объекты S3;
- временные файлы compaction.

Их нужно бэкапить отдельно.

## Полезные запросы

```sql
SELECT * FROM mdp.backup_manifest WHERE kind = 'catalog';

SELECT path, size_bytes
FROM mdp.backup_manifest
WHERE kind = 'managed_file'
ORDER BY path;
```
