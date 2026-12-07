# Сценарии использования

MDTPDB — аналитическая БД, не замена OLTP. Ниже три сценария и ограничения,
которые важно учитывать.

## 1. Просто БД для аналитиков

**Сценарий:** небольшой команде нужно одно место для аналитических таблиц,
ad-hoc SQL и знакомых клиентов, без эксплуатации полноценного PostgreSQL.

**Запуск:**

```bash
docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=change-me \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest
```

Создать базу и выдать доступ (суперпользователем):

```sql
CREATE DATABASE analytics;
GRANT CONNECT ON DATABASE analytics TO analyst;
```

Пользователи сейчас создаются через окружение, а не `CREATE USER`:
запустите/перезапустите сервер с `MDTPDB_USER=analyst`,
`MDTPDB_PASSWORD=change-me` (и при необходимости `MDTPDB_SUPERUSER=0`), затем
выдайте права. Bootstrap-пользователь создаётся в каталоге, если его ещё нет.

Аналитики подключаются через psql или DBeaver:

```bash
psql "host=127.0.0.1 port=55432 dbname=analytics user=analyst"
```

```sql
SELECT * FROM events LIMIT 10;

CREATE TEMP TABLE top_customers AS
SELECT customer_id, sum(amount) AS revenue
FROM sales
GROUP BY customer_id
ORDER BY revenue DESC
LIMIT 10;

SELECT * FROM top_customers;
```

**Почему подходит:** PostgreSQL wire, DuckDB в сессии, лимиты ресурсов,
гранты и временные таблицы. Аналитикам не нужно управлять parquet-файлами.

**Ограничения:** постоянные таблицы для SQL-клиентов только для чтения;
загрузка — через Arrow Flight или сохранение временной таблицы. Join’ы таблиц
каталога и часть экзотического синтаксиса ограничены PG-фронтендом; используйте
широкую витрину или `mdtpdb_query('<sql>')`.

## 2. Чтение parquet-папок из S3 через PostgreSQL-инструменты

**Сценарий:** данные лежат parquet-префиксами в S3/MinIO, аналитики хотят
смотреть их из DBeaver через PostgreSQL-драйвер.

**Настройка:** включить S3 на сервере (креды остаются на сервере):

```yaml
s3:
  enabled: true
  region: eu-central-1
  endpoint: ""              # MinIO: http://minio:9000
  access_key_id: ""
  secret_access_key: ""
  url_style: vhost          # path для MinIO
  use_ssl: true
  install_extension: true
```

Зарегистрировать префикс как read-only внешнюю таблицу:

```sql
CREATE EXTERNAL TABLE events_s3
STORED AS PARQUET
LOCATION 's3://my-bucket/events/';
```

В DBeaver создать PostgreSQL-подключение к MDTPDB (host, port `55432`, база,
пользователь/пароль, SSL по настройке). Таблица выглядит как обычная:

```sql
SELECT event_type, count(*)
FROM events_s3
GROUP BY event_type;
```

**Почему подходит:** DBeaver, psql, BI и `psycopg` читают S3 parquet без
S3 SDK; DuckDB `httpfs` делает range reads и inference схемы.

**Ограничения:** S3-внешние таблицы только для чтения; MDTPDB не делает ingest,
compaction и удаление объектов S3. S3-креды общие для сервера, не на
пользователя. Join’ы таблиц каталога имеют обычное ограничение PG-фронтенда;
для сложных join’ов — широкая внешняя таблица, временная таблица или
`mdtpdb_query('<sql>')`.

## 3. Витрины для отчётов (например, Superset)

**Сценарий:** инженеры публикуют широкую read-only витрину; Superset
подключается по PostgreSQL и строит графики/дашборды.

**Собрать витрину:**

Лучше одну широкую таблицу, чтобы BI не делал join’ы:

```sql
CREATE TEMP TABLE sales_mart_tmp AS
SELECT customer_id, region, category, sum(amount) AS revenue
FROM sales
GROUP BY customer_id, region, category;

CREATE TABLE sales_mart AS SELECT * FROM sales_mart_tmp;
```

Если витрина собирается вне SQL-пути, загрузить через Arrow Flight:

```python
from mdtpdb.protocols.flight_client import MdtpFlightClient

client = MdtpFlightClient("grpc://127.0.0.1:8815")
client.login(user="admin", password="change-me", database="analytics")
client.put(mart_table, "sales_mart", database="analytics", mode="overwrite")
client.logout()
```

Выдать read-only доступ:

```sql
GRANT SELECT ON TABLE sales_mart TO analyst;
```

В Superset добавить PostgreSQL:

```
postgresql+psycopg2://analyst:change-me@mdtpdb.example.com:55432/analytics?sslmode=require
```

Если приватный CA — настроить `sslrootcert` и `sslmode=verify-full`. Используйте
отдельного read-only пользователя.

**Почему подходит:** Superset говорит по PostgreSQL; витрины — обычные таблицы
каталога; DuckDB быстро считает агрегаты; гранты оставляют пользователя
read-only.

**Ограничения:** нет транзакций/OLTP; метаданные Superset держите в отдельной
БД. Сложные join’ы и PostgreSQL-специфичный SQL могут требовать широкой
витрины или `mdtpdb_query`. Для больших дашбордов делайте отдельные витрины,
а не join многих таблиц каталога в каждом чарте.

## Что выбрать

| Задача | Рекомендация |
|---|---|
| Ad-hoc анализ небольшой команды | managed-таблицы + временные таблицы |
| Читать готовый S3 parquet | read-only внешняя таблица |
| BI-дашборды | одна широкая витрина на домен, только `SELECT` |
| ETL/исходные данные | строить вне MDTPDB, загружать через Flight |
| Source of truth | оставить upstream; MDTPDB — слой аналитики |
