# Quick start

Five minutes from a running server to a table with rows.

## 1. Start the server

Windows, project virtual environment:

```powershell
$env:MDTPDB_USER = "admin"
$env:MDTPDB_PASSWORD = "secret"
.\.venv\Scripts\python.exe -m mdtpdb.server
```

Linux, from a source checkout (Compose builds the local image):

```bash
docker compose up -d --build
```

Or run the published image directly:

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

The server starts on PostgreSQL `5432` and Arrow Flight `8815`. The Compose
stack and the published image publish PostgreSQL on `55432`, Flight on
`58815`, and metrics on `127.0.0.1:9090`.

## 2. Connect

Windows/source build:

```bash
psql "host=127.0.0.1 port=5432 user=admin dbname=main"
```

Docker Compose:

```bash
psql "host=127.0.0.1 port=55432 user=admin dbname=main"
```

The bootstrap user is always a superuser. Create regular users with `CREATE USER`.

> `psql` and JDBC/pgJDBC are mandatory test clients. DBeaver is the only
> tested GUI/SQL UI; other GUI tools are not part of the test matrix.
> Power BI's built-in PostgreSQL connector has also been smoke-tested in
> DirectQuery mode for connection setup, table loads, basic aggregations,
> filters and date extraction (`YEAR()` → `extract`).

In DBeaver use the PostgreSQL driver with the same host, port, database `main`,
user `admin`, password `secret`, SSL disabled. Any database used in a connection
must already exist in the catalog; `postgres` is not created automatically.
If first-login password change is enabled, open a SQL editor and run
`ALTER USER current_user WITH PASSWORD 'new-secret'` before querying tables.

## 3. Insert rows and select

```sql
-- smoke test
SELECT 42 AS answer;

-- temporary table: writes are allowed only here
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

Expected result:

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

## 4. Make it permanent

```sql
CREATE TABLE demo_archive AS
SELECT * FROM demo;

SELECT * FROM demo_archive ORDER BY id;
```

The new table is registered in the catalog and is visible to other connections
to the same database. New bulk data arrives through Arrow Flight `do_put`.
Permanent DML is also available, but **use batched INSERTs** (hundreds to
thousands of rows per statement), not row-by-row loading:

```sql
CREATE OR REPLACE TABLE demo_archive AS
SELECT * FROM demo;
```

## 5. Clean up

```sql
DROP TABLE demo_archive;
DROP TABLE demo;
```

## Notes

- `CREATE TEMP TABLE` is session-local and survives an idle session suspension.
- `INSERT`/`UPDATE`/`DELETE` work on temporary tables and on managed catalog
  tables through the DML queue. Bulk loading must use Arrow Flight; if DML is
  used, send batched INSERTs.
- A table created with `CREATE TABLE ... AS SELECT` is a normal catalog table;
  `CREATE TABLE` without `AS SELECT` is not supported.
- Data loading with a Python client is shown in
  [`examples/load_flight.py`](../examples/load_flight.py); see
  [Data loading](data-loading.md).
- A standalone DuckDB database can be imported with
  `SELECT mdp_import_duckdb('/path/file.duckdb', 'name');` (superuser only);
  see [data loading](data-loading.md#4-importing-a-duckdb-database).

## Examples

More runnable loading, query and administration scripts are in the
[examples catalogue](../examples/README.md).
