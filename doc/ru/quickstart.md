# Быстрый старт

Пять минут от запущенного сервера до таблицы с данными.

## 1. Запустить сервер

Windows, проектное окружение:

```powershell
$env:MDTPDB_USER = "admin"
$env:MDTPDB_PASSWORD = "secret"
.\.venv\Scripts\python.exe -m mdtpdb.server
```

Linux, из исходников (Compose собирает локальный образ):

```bash
docker compose up -d --build
```

Или готовый образ:

```bash
docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 \
  -p 127.0.0.1:9090:9090 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0 \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest
```

Сервер слушает PostgreSQL `5432` и Arrow Flight `8815`. В Compose и в
опубликованном образе PostgreSQL доступен на `55432`, Flight — на `58815`,
метрики — на `127.0.0.1:9090`.

## 2. Подключиться

Windows/сборка из исходников:

```bash
psql "host=127.0.0.1 port=5432 user=admin dbname=main"
```

Docker Compose:

```bash
psql "host=127.0.0.1 port=55432 user=admin dbname=main"
```

Bootstrap-пользователь всегда суперпользователь. Обычных пользователей создавайте через `CREATE USER`.

> `psql` и JDBC/pgJDBC — обязательные тестовые клиенты. DBeaver — единственный
> тестируемый GUI/SQL-интерфейс; остальные GUI-инструменты не входят в
> тестовую матрицу.
> Встроенный PostgreSQL-коннектор Power BI также проверен в режиме DirectQuery
> для базовых сценариев: подключение, загрузка таблиц, простые агрегаты,
> фильтры и извлечение дат (`YEAR()` → `extract`).

В DBeaver — драйвер PostgreSQL, тот же host/port, база `main`, пользователь
`admin`, пароль `secret`, SSL выключен. База в подключении должна существовать
в каталоге; база `postgres` не создаётся автоматически. Если включена смена первого пароля, выполните `ALTER USER current_user WITH PASSWORD 'new-secret'` в SQL editor до запросов к таблицам.

## 3. Вставить записи и выбрать

```sql
-- проверка соединения
SELECT 42 AS answer;

-- временная таблица: запись разрешена только в неё
CREATE TEMP TABLE demo (
    id INTEGER,
    name VARCHAR,
    amount DOUBLE
);

INSERT INTO demo (id, name, amount) VALUES
    (1, 'alpha', 10.50),
    (2, 'beta', 20.00),
    (3, 'gamma', 7.25);

SELECT id, name, amount
FROM demo
ORDER BY id;

SELECT count(*) AS rows, sum(amount) AS total
FROM demo;
```

Ожидаемый результат:

```
 id |  name  | amount
----+--------+--------
  1 | alpha  |   10.5
  2 | beta   |     20
  3 | gamma  |   7.25

 rows | total
------+-------
    3 | 37.75
```

## 4. Сделать таблицу постоянной

```sql
CREATE TABLE demo_archive AS
SELECT * FROM demo;

SELECT * FROM demo_archive ORDER BY id;
```

Таблица регистрируется в каталоге и видна другим подключениям к той же базе.
Новые массовые данные загружаются через Arrow Flight `do_put`. Permanent DML
тоже доступен, но **используйте батчевые INSERT** (сотни–тысячи строк в
statement), а не построчную загрузку:

```sql
CREATE OR REPLACE TABLE demo_archive AS
SELECT * FROM demo;
```

## 5. Удалить

```sql
DROP TABLE demo_archive;
DROP TABLE demo;
```

## Замечания

- `CREATE TEMP TABLE` живёт в сессии и переживает приостановку по простою.
- `INSERT`/`UPDATE`/`DELETE` работают с временными таблицами и с managed-таблицами
  каталога через DML-очередь. Массовую загрузку нужно делать через Arrow Flight;
  если используется DML — только батчевые INSERT.
- `CREATE TABLE ... AS SELECT` создаёт обычную таблицу каталога; `CREATE TABLE`
  без `AS SELECT` не поддерживается.
- Загрузка данных из Python — в [`testing/flight_demo.py`](../../testing/flight_demo.py)
  и руководстве пользователя.
- Отдельную базу DuckDB можно импортировать командой
  `SELECT mdp_import_duckdb('/path/file.duckdb', 'name');` (только
  суперпользователь); см. [загрузка данных](data-loading.md#импорт-базы-duckdb).

## Примеры

Готовые скрипты загрузки, запросов и администрирования — в
[каталоге примеров](../../examples/README.md).
