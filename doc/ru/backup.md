# Манифест бэкапа

MDTPDB — аналитический сервер: исходные данные обычно восстановимы из
upstream-систем. Бэкап опционален и выполняется на уровне файлов, а не заменяет
пайплайны источников.

Движок отдаёт точный список файлов:

```sql
SELECT * FROM mdtpdb.backup_manifest;
```

Это read-only манифест; MDTPDB ничего не копирует.

## Колонки манифеста

| Колонка | Значение |
|---|---|
| `kind` | `catalog`, `catalog_wal`, `managed_file` или `external_table` |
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

Функция требует суперпользователя. В манифест не входят временные БД сессий
(`data/sessions`), конфигурация и сертификаты.

## Что копировать

1. `catalog` и, если есть, `catalog_wal`.
2. Все `managed_file`.
3. `external_table` — информационно: локальную внешнюю папку можно копировать
   отдельно; S3 остаётся в S3 и MDTPDB его не копирует.

У внешних таблиц нет managed-манифеста файлов. Копировать ли их папку, решает
владелец данных; каталог это не отслеживает.

## Консистентный бэкап

Каталог — живой DuckDB-файл, а compaction может удалять parquet после grace
period. Обычный `cp` при работающем сервере не даёт консистентный бэкап.

Рекомендуется:

1. Остановить сервер (или сделать snapshot файловой системы/тома).
2. Скопировать файлы манифеста с остановленного тома.
3. Запустить сервер и проверить несколько таблиц.

Online-режим:

1. Прочитать `mdtpdb.backup_manifest` и запомнить `snapshot_version`.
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

## Восстановление

1. Остановить MDTPDB.
2. Вернуть catalog и parquet-файлы на **те же пути**, что в манифесте.
3. Использовать ту же версию DuckDB; формат каталога версионно-зависим.
4. Запустить сервер и выполнить `SELECT count(*)` по нескольким таблицам.

S3-внешние таблицы восстанавливать в MDTPDB не нужно: их записи каталога
указывают на существующий URI.

## Чего нет в манифесте

- `data/sessions` (временные БД сессий);
- TLS-сертификаты, S3-креды и `config/server.yaml`;
- объекты S3;
- временные файлы compaction.

Их нужно бэкапить отдельно.

## Полезные запросы

```sql
SELECT * FROM mdtpdb.backup_manifest WHERE kind = 'catalog';

SELECT path, size_bytes
FROM mdtpdb.backup_manifest
WHERE kind = 'managed_file'
ORDER BY path;
```
