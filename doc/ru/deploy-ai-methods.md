# Развёртывание узла ai-methods на других машинах сети

Ветка для узлов `aidsql`:

```text
Branch:  ai-methods
Base:    feature/partitioning
Commit:  ae024cd
Image:   cap83/mdtpdb:dev-ai-methods
Alias:   cap83/mdtpdb:ai-methods
Digest:  sha256:486a32f88a4c6ec9caba3cb73cbda86183fa438352fd6a0695aaec53d2f48ac0
```

Образ содержит только код. Каталог и parquet-данные — отдельное состояние
хоста/volume.

## 1. Получить образ

```bash
docker pull cap83/mdtpdb:dev-ai-methods
```

Если образа нет в registry, собрать из ветки:

```bash
git clone https://github.com/cap83/mdtpdb.git
cd mdtpdb
git checkout ai-methods
docker build --network=host -t cap83/mdtpdb:dev-ai-methods .
```

Сборка холодного кеша занимает 20–40 минут (компилируется патченный riffq).
На текущей LAN Docker Hub credentials есть на `192.168.0.195`.

Офлайн-перенос:

```bash
docker save cap83/mdtpdb:dev-ai-methods | gzip > mdtpdb-dev-ai-methods.tar.gz
scp mdtpdb-dev-ai-methods.tar.gz user@new-host:/tmp/
# на новой машине
gunzip -c /tmp/mdtpdb-dev-ai-methods.tar.gz | docker load
```

## 2. Запустить узел

```bash
sudo mkdir -p /srv/mdtpdb/data /srv/mdtpdb/parquet
```

```bash
docker run -d --name mdtpdb-ai --restart unless-stopped \
  --shm-size=1g \
  -p 55451:5432 \
  -p 58851:8815 \
  -p 59091:9090 \
  -e MDTPDB_USER=admin \
  -e MDTPDB_PASSWORD='change-me' \
  -e MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0 \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -e MDTPDB_DB_NAME=nyc \
  -e MDTPDB_DB_PATH=/app/data/nyc \
  -v /srv/mdtpdb/data:/app/data \
  -v /srv/mdtpdb/parquet:/data/parquet:ro \
  cap83/mdtpdb:dev-ai-methods
```

Порты слева — host-порты, внутри контейнера всегда `5432/8815/9090`.
Для каждой машины выбирай свободные host-порты. `MDTPDB_DB_NAME`/`PATH`
задаются до первого старта. На существующем volume bootstrap-пароль не
меняет пароль уже существующего пользователя.

Проверка:

```bash
docker exec mdtpdb-ai python tools/smoke_test.py \
  grpc://127.0.0.1:8815 admin 'change-me'
```

## 3. Данные

### Пустой узел

Просто запусти контейнер; таблицы создавай через Flight `materialize`/`do_put`.

### Внешняя parquet-папка

Смонтируй датасет в контейнер по тому же пути, что будет в каталоге:

```sql
CREATE DATABASE nyc;
CREATE SCHEMA fhv;
```

```text
Flight action register_folder:
{"database":"nyc","schema":"fhv","table":"trips",
 "location":"/data/parquet/fhv","tags":["external"]}
```

### Полная копия данных 4070

```text
Источник: /home/anton/mdtpdb-data         -> /app/data
Parquet:  /home/anton/mdtpdb-parquet      -> /data/parquet
```

Для согласованной копии останови source или используй snapshot, затем:

```bash
rsync -a --delete SOURCE:/home/anton/mdtpdb-data/ /srv/mdtpdb/data/
rsync -a --delete SOURCE:/home/anton/mdtpdb-parquet/ /srv/mdtpdb/parquet/
```

Внешние таблицы хранят абсолютный путь `/data/parquet/...`; на новой машине
он должен существовать внутри контейнера. Managed-таблицы лежат относительно
`/app/data`.

### Копирование таблицы через Flight

```text
Flight action copy_table:
{
  "source_uri":"grpc://192.168.0.147:58850",
  "source_user":"admin",
  "source_password":"<source password>",
  "source_database":"nyc",
  "source_schema":"fhv",
  "source_table":"trips",
  "target_database":"nyc",
  "target_schema":"fhv",
  "target_table":"trips_copy",
  "mode":"create"
}
```

Целевая нода сама подключается к source Flight и читает поток батчами.
Для партиционированной исходной таблицы сначала создай целевую таблицу с
такой же схемой партиций и используй `mode=append`: `copy_table` переносит
строки, но не partition DDL. В unpartitioned цель таблица приедет без
партиционирования.

## 4. Сеть

- `PG` — клиенты/psql/DBeaver; `Flight` — API, `copy_table`, передача данных.
- 4070: `192.168.0.147`, PG `55450`, Flight `58850`, metrics `59090`.
- Новая нода: свои host-порты; открыть Flight (и при необходимости PG) в
  firewall. `copy_table` требует, чтобы target видел source Flight.
- Внутри одной Docker-сети используй `grpc://<service>:8815`, между хостами —
  `grpc://<host>:<host-flight-port>`.
- TLS выключен на текущих узлах (`grpc://`); для `grpc+tls://` нужен
  соответствующий CA/сертификат в конфиге.

## 5. Текущий тестовый узел 4070

```text
Host:      192.168.0.147
Container: mdtpdb-async-dml-test
Image:     cap83/mdtpdb:dev-ai-methods
PG:        55450
Flight:    58850
Database:  nyc
Table:     fhv.trips_partitioned (93 партиции, 165 597 631 строк)
Source:    fhv.trips (external, не изменялась)
```

Подробный API-справочник: [ai-api.md](ai-api.md).
