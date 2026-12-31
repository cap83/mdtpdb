# MDTPDB — user guide

MDTPDB (Metadata-Driven Tabular Platform, DuckDB Backend) is an analytical
platform for tabular data: metadata lives in a DuckDB catalog, data lives in
folders of parquet files. The catalog defines which tables exist, where their
data lives and who may access it; SQL is rewritten from the catalog before
execution. Users connect over the PostgreSQL wire protocol and write plain SQL
(DuckDB dialect); data is loaded over Arrow Flight.

> **Beta until 1.0.** MDTPDB is under active development: APIs, the catalog
> schema, SQL behavior and on-disk formats may change without notice, and no
> stability or security guarantees are provided yet.

Two ports:

| Port | Protocol | Purpose |
|---|---|---|
| `pg_port` (default 5432) | PostgreSQL wire | queries, psql, BI clients |
| `flight_port` (default 8815) | Arrow Flight | data loading, health, compaction |

## 1. Quick start

```powershell
cd <repository>
.\.venv\Scripts\python.exe -m mdtpdb.server
```

On the first start the server:

1. copies the empty catalog template (`config/catalog_template.duckdb`) to
   `data/system.db` if the catalog file does not exist;
2. creates the default database `main` (folder `data/main`, schema `public`);
3. binds both ports.

Stop it with `Ctrl+C`.

Run the server from the project root: relative config paths resolve against the
current directory.

## 2. Configuration

Default file: `config/server.yaml` (override with `--config <file>` or the
`MDTPDB_CONFIG` environment variable).

| Key | Default | Meaning |
|---|---|---|
| `metadata_db` | `data/system.db` | metadata catalog file |
| `metadata_template` | `config/catalog_template.duckdb` | empty catalog template |
| `default_db_name` | `main` | database created for an empty catalog |
| `default_db_path` | `data/main` | its data folder |
| `temp_root` | `data/tmp` | root for session and worker temporary files |
| `host` | `0.0.0.0` | bind address for both listeners |
| `pg_port` | `5432` | PostgreSQL port |
| `flight_port` | `8815` | Arrow Flight port |
| `compaction.*` | see section 9 | background compaction |
| `parquet.compression` | `snappy` | managed parquet compression: `snappy` / `zstd` / `none` |
| `dml.queue_size` | `10000` | maximum pending permanent DML jobs |
| `dml.insert_batch_jobs` | `64` | maximum consecutive INSERTs coalesced into one parquet file |
| `dml.insert_batch_wait_ms` | `250` | coalescing window for sequential INSERTs |
| `sessions.max_sessions` | `50` | concurrent sessions |
| `sessions.max_sessions_per_user` | `0` | per-user session cap; `0` disables it |
| `sessions.memory_per_session_mb` | `0` | explicit session memory limit in MiB (0 = auto) |
| `sessions.threads_per_session` | `0` | explicit threads per session (0 = auto by physical cores) |
| `sessions.idle_timeout_seconds` | `900` | close an idle session process after this time (0 = never) |

Environment overrides (bootstrap and runtime settings; DML variables override
the `dml` YAML block):

| Variable | Meaning |
|---|---|
| `MDTPDB_CONFIG` | path to the YAML config |
| `MDTPDB_USER` / `MDTPDB_PASSWORD` | create the bootstrap superuser on first start; existing password is not reset |
| `MDTPDB_DB_NAME` / `MDTPDB_DB_PATH` | create a database with this name/path |
| `MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE` | `0` by default; `1` forces first-login change |
| `MDTPDB_DML_QUEUE_SIZE` | maximum pending permanent DML jobs (default `10000`) |
| `MDTPDB_DML_INSERT_BATCH_JOBS` | maximum consecutive INSERTs coalesced into one file (default `64`) |
| `MDTPDB_DML_INSERT_BATCH_WAIT_MS` | short coalescing window for sequential INSERTs (default `250`) |

Authentication: while the catalog has no users, everyone can connect (a warning
is logged). Once a user exists, a password is required on both the PostgreSQL
port and Flight.

Session threads default to the usable physical-core table: up to 4 — all
available, 5–6 — 3, 7–16 — 4, 17–32 — 8, more than 32 — 16. Memory is sized as
`worker_memory × threads / physical_cores`, where `worker_memory` is
`workers.process_memory_mb` when set, otherwise `workers.cgroup_memory_mb`,
otherwise 80% of physical RAM. It is a limit, not a reservation, so sessions may
overcommit. `memory_per_session_mb` / `threads_per_session` set explicit limits.
Without cgroup/Job Object limits the server runs in an unsafe mode; see the
[configuration reference](configuration-reference.md#8-sessions). The plan and
current load are visible in `mdp.resources` and in `health`.

A user may request more resources for their session (requires the `CONNECT`
privilege on the database or a superuser):

```sql
-- per-session memory
SET mdp_memory_limit = '2GB';
-- per-session threads
SET mdp_threads = 4;
-- back to the automatic memory limit
SET mdp_memory_limit = 'auto';
-- back to automatic threads
SET mdp_threads = 0;
```

Grant the privilege with: `GRANT CONNECT ON DATABASE analytics TO alice`.
Without it the command fails with `42501`. The command returns the effective
limits and the resource mode.

## 3. Connecting

> **Tested clients.** `psql` and JDBC/pgJDBC are mandatory test clients;
> `psycopg` is also covered by protocol tests. DBeaver is the only tested
> GUI/SQL UI. Other GUI tools are not tested and may behave differently.

psql:

```bash
psql "host=127.0.0.1 port=5432 user=admin dbname=analytics"
```

Python (psycopg):

```python
import psycopg

with psycopg.connect(
    "postgresql://admin:secret@127.0.0.1:5432/analytics",
    connect_timeout=5,
) as conn:
    with conn.cursor() as cur:
        cur.execute("select count(*) from events")
        print(cur.fetchall())
```

The database name in the connection string must exist in the catalog (for
example `main` or a previously created database). riffq 0.4.1 rejects an
unknown database at connect time, so connect to `main` first, run
`CREATE DATABASE`, then reconnect to the new database.

### Power BI DirectQuery (basic compatibility)

Power BI Desktop can connect through its built-in PostgreSQL connector in
DirectQuery mode. Basic scenarios have been smoke-tested: connection setup and
Npgsql type discovery, loading tables, simple aggregations and filters, and
date extraction (`YEAR()` is sent as PostgreSQL `extract`). Use the PostgreSQL
connector with the database administrator credentials and select DirectQuery.

Power BI does not allow some DAX expressions, such as `FORMAT`, in DirectQuery
calculated columns; that restriction is imposed by Power BI itself. Use date
parts (`YEAR`, `MONTH`, `QUARTER`) or native SQL with `date_trunc`/`EXTRACT`.
Deeper DirectQuery, relationship and time-intelligence coverage is not part of
the basic compatibility check yet. For a manual DAX coverage harness against the
local SSAS instance started by Power BI Desktop, see
[`testing/powerbi/README.md`](../testing/powerbi/README.md) and the checked-function
report [`doc/powerbi-dax-coverage.md`](powerbi-dax-coverage.md).

### Large tables in DBeaver

When you open a table in the DBeaver data editor, it runs a plain
`SELECT ... FROM table` and asks the driver for a page. For PostgreSQL/JDBC,
`fetchSize` only uses a server-side portal when **auto-commit is off**.
DBeaver connections default to auto-commit on: the driver then sends no row
limit and the server returns the whole table.

Before opening a large table:

1. turn off **Auto-commit** in the DBeaver toolbar (or in the connection
   settings);
2. set the data-editor **Fetch size** to `200`.

The server now streams Arrow batches lazily, so the first portal page does not
materialise the whole result. As a fallback, open the table through the SQL
editor with an explicit limit:

```sql
SELECT * FROM fhv.trips LIMIT 200;
```

## 4. Catalog commands

They run over the PostgreSQL port and change the metadata catalog.

```sql
-- databases and schemas
-- folder data/analytics
CREATE DATABASE analytics;
CREATE DATABASE analytics LOCATION 'C:/data/analytics';
CREATE SCHEMA ingest;

-- register a table from an existing parquet folder
CREATE EXTERNAL TABLE trips
STORED AS PARQUET LOCATION 'C:/data/trips';
CREATE EXTERNAL TABLE ingest.trips
LOCATION 'C:/data/trips';

-- views
CREATE VIEW recent AS
SELECT * FROM trips WHERE pickup_date >= DATE '2024-01-01';

-- drop
DROP TABLE IF EXISTS trips;
DROP VIEW IF EXISTS recent;

-- permissions
GRANT SELECT ON trips TO alice;
GRANT SELECT, INSERT ON trips TO alice;
GRANT CREATE ON SCHEMA public TO alice;
GRANT DELETE ON DATABASE analytics TO alice;

-- inspect
SHOW DATABASES;
SHOW SCHEMAS;
SHOW TABLES;
```

Rules:

- `CREATE DATABASE` without `LOCATION` uses `data/<name>`;
- a new database starts with the `public` schema;
- `CREATE EXTERNAL TABLE … STORED AS PARQUET LOCATION '<folder>'` does not copy
  data: it reads columns from the folder (`**/*.parquet`, schemas merged by
  name) and stores the path in the catalog; `STORED AS PARQUET` is optional;
- one statement per query.

## 5. Loading data (Flight)

For a complete comparison of Flight ingestion and parquet folders, batching
advice and runnable scripts, see [Data loading](data-loading.md) and the
[examples index](../examples/README.md).

```python
import pyarrow as pa
from mdtpdb_client import MdtpFlightClient

flight = MdtpFlightClient("grpc://127.0.0.1:8815")
flight.login(user="admin", password="secret", database="analytics")

table = pa.table({
    "id": [1, 2, 3],
    "name": ["alpha", "beta", "gamma"],
    "amount": [1.5, 2.5, 3.5],
})

result = flight.put(table, "events", database="analytics", mode="append")
print(result)
```

Response:

```python
{
  "database": "analytics", "schema": "public", "table": "events",
  "location": "data/analytics/public/events",
  "file": "part-1d131c7dadcf.parquet",
  "rows": 3, "columns": 3,
  "registered": True,      # the table was registered just now
  "mode": "append",
}
```

Modes:

- `mode="append"` (default) — add a file to the table;
- `mode="overwrite"` — replace the table data (the manifest is swapped
  atomically; old files are removed by compaction after `grace_seconds`).

When the catalog has users, `put` requires an active session (`login`).
Permissions: `CREATE` on the schema for a new table, `INSERT` for an existing one.

Runnable example: [`testing/flight_demo.py`](../testing/flight_demo.py) — health,
login, Arrow upload, Arrow/pandas queries, rerun with `--mode append` or
`overwrite`. The pandas preview needs the examples extra
(`pip install -e ".[examples]"`, or `pip install "mdtpdb-client[pandas]"` for a
separate client):

```powershell
.\.venv\Scripts\python.exe testing\flight_demo.py --uri grpc://localhost:58815 `
    --user admin --password secret --database demo
```

### Importing a DuckDB database

A standalone DuckDB file can be copied into a new MDTPDB database without a
Flight client:

```sql
SELECT mdp_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

The source file must be readable by the server process and the caller must be a
superuser. All base tables from the file's user schemas are exported to
parquet; DuckDB `main` becomes MDTPDB `public`. Views, indexes, constraints and
sequences are not copied. The result row reports `database`, `schemas`,
`tables`, `rows`, `views_skipped` and `location`.

Existing database names are never overwritten. See
[data loading](data-loading.md#4-importing-a-duckdb-database) for the full procedure, the
official TPC-H example and security notes.

## 6. Queries

```sql
SELECT * FROM events;
SELECT region, sum(amount) FROM events GROUP BY region;
SELECT e.id, c.name FROM events e JOIN customers c ON e.customer_id = c.id;

-- session temporary table
CREATE TEMP TABLE top AS SELECT * FROM events ORDER BY amount DESC LIMIT 10;
SELECT * FROM top;
```

Temporary tables are stored in the session's DuckDB file, so they survive
process suspension after idle time (see section 10).

Catalog tables are transparently replaced with parquet reads — you never need to
know file paths.

### Saving a temporary table

A query result can be made permanent:

```sql
CREATE TEMP TABLE tmp AS SELECT * FROM events WHERE amount > 100;
CREATE TABLE events_archive AS SELECT * FROM tmp;
```

Or directly `CREATE TABLE events_archive AS SELECT …` without the intermediate
temporary table. The session process writes parquet itself with DuckDB
`COPY … TO` — data never passes through the parent process; the catalog only
receives the file name. The `CREATE` privilege on the schema is required. An existing name is
`42P07`; `CREATE TABLE IF NOT EXISTS` is a no-op when the table exists;
`CREATE OR REPLACE TABLE` replaces the data. `CREATE TABLE` without
`AS SELECT` creates an empty managed table, so DBeaver can create a target
before issuing DML.

Allowed: `SELECT`/`UNION`, `CREATE TEMP TABLE … AS SELECT`, dropping temporary
tables, `INSERT`/`UPDATE`/`DELETE` on temporary tables, queued permanent DML,
`SHOW`, `DESCRIBE`, `EXPLAIN`, `SET`, `PRAGMA`.

### Two kinds of DML: TEMP vs permanent

Do not read `INSERT` as one feature. MDTPDB has two distinct DML paths:

| | `CREATE TEMP TABLE` + DML | `CREATE TABLE` + DML |
|---|---|---|
| Execution | native DuckDB in the session | parent-side async queue |
| Syntax | full DuckDB DML | basic `INSERT VALUES/SELECT`, `UPDATE`, `DELETE` |
| `RETURNING` / `ON CONFLICT` | yes | no, `0A000` |
| Result | normal DuckDB result | `queued` + `operation_id` |
| `WAIT` | no | yes |
| WAL / `mdp.dml_queue` | no | yes |
| Survives disconnect | no | yes |
| Permissions | none (session-local) | table privileges |

**TEMP table — native DuckDB DML:**

```sql
CREATE TEMP TABLE tmp_candles (
    dt DATE PRIMARY KEY,
    open DOUBLE,
    close DOUBLE
);
INSERT INTO tmp_candles
SELECT dt, open, close FROM market.candles
WHERE dt >= DATE '2026-01-01';

INSERT INTO tmp_candles VALUES ('2026-01-02', 100.0, 101.0)
ON CONFLICT (dt) DO UPDATE SET close = excluded.close;

UPDATE tmp_candles SET close = close + 1 WHERE dt = DATE '2026-01-02';
DELETE FROM tmp_candles WHERE close < 0;
```

This is ordinary DuckDB. `RETURNING`, `ON CONFLICT`, DuckDB casts and other
native syntax work. There is no queue and no `WAIT`; the statement completes
synchronously. TEMP tables live in the session DuckDB file and disappear when
the client disconnects.

**Permanent table — queued MDTPDB DML:**

```sql
CREATE TABLE market.candles (
    dt DATE, open DOUBLE, close DOUBLE
);

INSERT INTO market.candles VALUES (DATE '2026-01-02', 100.0, 101.0);
UPDATE market.candles SET close = 102.0 WHERE dt = DATE '2026-01-02' WAIT 30;
DELETE FROM market.candles WHERE close < 0 WAIT 30;
```

Permanent DML returns `queued`; the write happens later in the parent process.
Use `WAIT` if the next statement must see it, or poll `mdp.dml_queue`
(superuser only).

**Name resolution:** an unqualified TEMP table shadows a catalog table with the
same name for the whole session: `SELECT`, DML and `DROP TABLE` use the TEMP
table. Use a schema-qualified name (`public.events`) to reach the catalog table
while the TEMP table exists. Qualified catalog DML goes through the permanent
queue; DML on the unqualified name stays native in the session.

### Permanent `INSERT` / `UPDATE` / `DELETE`

> **Use DML for loading only with batched INSERTs.** Put hundreds to thousands
> of rows into one `INSERT ... VALUES (...), (...)` or `INSERT ... SELECT`.
> Row-by-row INSERT is compatibility only: it creates many small parquet files
> and is slow. The normal bulk-loading path is Arrow Flight `do_put`.

Permanent DML is queued and executed by one parent-side writer. It exists for
tool compatibility (DBeaver, loaders that send single-row statements); for
large loads use Arrow Flight `do_put` instead. The client gets `queued` and an
`operation_id` immediately, and can inspect progress in `mdp.dml_queue`
(superuser only):

```sql
INSERT INTO public.events VALUES (1, 'a');
UPDATE public.events SET value = 'b' WHERE id = 1 WAIT 30;
DELETE FROM public.events WHERE id = 1 WAIT 30;
```

Only basic `INSERT VALUES/SELECT`, `UPDATE` and `DELETE` are supported.
`RETURNING` and `ON CONFLICT` return `0A000`. `UPDATE`/`DELETE` rewrite only
affected parquet files in `.dml-staging/<operation_id>/` and swap the manifest
once; they are still queue operations, not transactions. Consecutive INSERT jobs for one table are written into one parquet file. The
queue writes accepted jobs to `data/dml.wal` as binary v2 records with a
CRC32 and fsync before returning `queued`; pending jobs are replayed after a
crash. `dml.group_fsync: true` batches concurrent enqueues into one fsync
barrier (default false), bounded by `group_fsync_window_ms` (5 ms),
`group_fsync_max_records` (256) and `group_fsync_max_bytes` (8 MiB). The dispatcher is bounded by
`dml.queue_size` or `MDTPDB_DML_QUEUE_SIZE` (default 10000), and the INSERT
coalescer by `dml.insert_batch_jobs` / `MDTPDB_DML_INSERT_BATCH_JOBS` (default
64), with a short `dml.insert_batch_wait_ms` /
`MDTPDB_DML_INSERT_BATCH_WAIT_MS` coalescing window (default 250 ms); when full,
submitters wait. Different tables are processed in parallel by per-table workers;
`dml.max_parallel_workers` / `MDTPDB_DML_MAX_PARALLEL_WORKERS` caps the number of
workers (default 4). One table always has exactly one worker, so its jobs stay
ordered. `WAIT` waits
for this job to finish, not for later jobs. There is still no transaction
isolation or rollback.

Fast reset and detach:

```sql
TRUNCATE TABLE public.events;
DETACH TABLE public.events TO '/app/data/archive/events';
```

`TRUNCATE` replaces the manifest with one empty parquet file without scanning
rows; old files are left for compaction. It requires `DELETE`.

`DETACH` is superuser-only: it unregisters the table and moves its whole folder
to an absolute target. The target must be outside every database folder and
must not already exist. Stop DML and readers before detaching a table.

Moving objects between schemas:

```sql
ALTER TABLE public.events SET SCHEMA archive;
ALTER VIEW public.report SET SCHEMA archive;
```

Only the object owner or a superuser may move it, and the caller needs `CREATE`
on the target schema. A managed table's folder moves with it; external/S3 data
stays at its current path. View references are rebased to the old schema, and
dependent views are updated when a table moves. The source and target must be in
the same database.

Blocked: `ATTACH`, `COPY`, `INSTALL`, `LOAD`, direct file access
(`read_parquet`, `read_csv`, …) — bypassing the catalog is closed.

### Raw SQL escape hatch

A few DuckDB constructs are rejected by the PostgreSQL frontend before MDTPDB
sees them. The main example is `ASOF JOIN`: DataFusion expects
`MATCH_CONDITION`, while DuckDB uses `ON`. Execute such a query in the session
with `mdp_query`:

```sql
SELECT * FROM mdp_query('
    SELECT t.symbol, t.ts, q.price
    FROM trades t
    ASOF JOIN quotes q
      ON t.symbol = q.symbol AND t.ts >= q.ts
    ORDER BY t.symbol, t.ts
');
```

Only the outer `SELECT mdp_query(...)` is parsed by DataFusion. The inner SQL
is executed in the session and still goes through the normal rewrite, catalog
resolution, permissions and forbidden-function checks. Double single quotes
inside the string (`''`). Prepared statements are supported.

`mdp_query` is intended for read queries that the frontend cannot parse; it
is not a way to bypass privileges or file-access restrictions.

## 7. Permissions

Privileges: `SELECT`, `INSERT`, `UPDATE`, `CREATE`, `DELETE`, `ALL`.
Grant targets: a table, a schema or a database — a grant on an ancestor covers
everything inside.

- a superuser can do anything;
- if a user has no grants at all, access is open (transition mode);
- `do_put` → `INSERT`/`CREATE`; queued permanent DML → `INSERT`/`UPDATE`/`DELETE`;
  `DROP` → `DELETE`; `CREATE VIEW` → `CREATE`; manual compaction → superuser only.

### Default privileges

The supported command is the function `mdp_alter_default_privileges`. It
defines privileges for objects that do not exist yet:

```sql
SELECT mdp_alter_default_privileges(
    'GRANT', 'TABLES', 'SELECT', 'alice', 'bob', 'public');
```

| Argument | Meaning |
|---|---|
| action | `GRANT` or `REVOKE` |
| kind | `TABLES` (tables and views) or `SCHEMAS` |
| privileges | comma-separated: `'SELECT, INSERT'`, `'ALL'` |
| grantee | user name |
| owner | whose future objects; `''` — current user |
| schema | `''` — all schemas of the current database |

Every new table or view created by `bob` in `public` then gets a `SELECT` grant
for `alice`. Existing objects are not changed.

- the owner or a superuser may set another owner; otherwise `42501`;
- without a schema the template covers all schemas of the current database;
- privileges: `TABLES` — `SELECT`, `INSERT`, `UPDATE`, `DELETE`, `ALL`; `SCHEMAS` —
  `USAGE`, `CREATE`, `ALL`;
- `REVOKE` removes the template; grants already issued stay;
- templates are stored in the catalog and survive restarts.

The `ALTER DEFAULT PRIVILEGES` syntax is not supported by the PG frontend yet
(riffq/DataFusion rejects it before MDTPDB); use the function.

## 8. Views

`CREATE VIEW` stores the SQL in the catalog. At query time the view is inlined as
a subquery with its tables rewritten:

```sql
CREATE VIEW big AS SELECT id FROM events WHERE amount > 100;
SELECT * FROM big;
```

Limitation: views store no columns, so `information_schema.columns` is empty for
them; grants cannot target a view directly — grant on the schema instead.

## 9. Compaction

Loading data in small blocks creates many small files. A background worker merges
them into larger ones (`merged-*.parquet`).

```yaml
compaction:
  enabled: true
  interval_seconds: 60
  min_file_size_mb: 32      # files smaller than this are "small"
  min_files: 4              # how many are needed to start
  target_file_size_mb: 128  # output file size
  grace_seconds: 300        # when old files may be deleted
  max_run_seconds: 120      # soft budget per run; 0 = unlimited
  max_batch_seconds: 30     # hard budget per merge; 0 = no interrupt
  defer_if_dml_pending: true # skip background compaction while DML is pending
```

Run it manually:

```python
flight = MdtpFlightClient("grpc://127.0.0.1:8815")
flight.login(user="admin", password="secret")

flight.compact(database="analytics", table="events")   # one table
flight.compact(database="analytics")                  # whole database
```

A manual run works even with `enabled: false`, ignores the `min_files` threshold
(two small files are enough), but still respects `grace_seconds` and the time
budgets. With configured users it requires a superuser. When time runs out,
finished batches are committed and unfinished tables wait for the next run.

## 10. Session monitoring

The system schema `mdtpdb` exposes running sessions and their metrics:

```sql
SELECT session_id, user_name, database_name, schema_name, client,
       started_at, state, current_query, last_query, queries
FROM mdp.sessions;

SELECT * FROM mdp.session_metrics;

SELECT s.user_name, m.read_bytes, m.write_bytes
FROM mdp.sessions s
JOIN mdp.session_metrics m USING (session_id);
```

`mdp.sessions`:

| Column | Meaning |
|---|---|
| `session_id` | session identifier |
| `user_name`, `database_name`, `schema_name` | connection context |
| `client` | client address (for PG: `ip:port`) |
| `started_at` | session start time |
| `state` | `running` (a query is executing) or `idle` |
| `current_query` | the query being executed (or NULL) |
| `last_query` | the last finished query |
| `queries` | number of queries executed |
| `memory_limit_bytes`, `threads` | effective limits of this session |
| `resource_mode` | `auto` (automatic sizing) or `requested` (explicit `SET`) |
| `requested_memory_bytes`, `requested_threads` | limits requested by the user |
| `current_query_started_at` | when the current query started |

`mdp.resources` — a single row with the plan: total memory and logical/physical
CPUs, usable CPUs, the worker memory budget and its source,
`threads_per_session`, `memory_per_session_bytes`, limit sources
(`auto`/`manual`), `max_sessions`, `max_sessions_per_user`, `active_sessions`,
`active_queries`.

`mdp.session_metrics` holds cumulative per-process counters:
`read_bytes`, `write_bytes`, `read_ops`, `write_ops` (real OS counters:
Windows `GetProcessIoCounters`, Linux `/proc/self/io`).

Permissions: a regular user sees only their own sessions, a superuser sees all.
A long query does not block monitoring: queries from different connections are
processed in parallel.

### System views for capacity and security

The `mdtpdb` schema also exposes operational views:

```sql
-- find the most expensive running query
SELECT session_id, user_name, database_name, duration_seconds,
       progress_percent, cpu_seconds, cpu_percent, memory_bytes,
       read_bytes, write_bytes
FROM mdp.active_queries
ORDER BY cpu_seconds DESC;

-- disk usage
SELECT * FROM mdp.database_sizes ORDER BY size_bytes DESC;
SELECT * FROM mdp.table_sizes ORDER BY size_bytes DESC;

-- host I/O and network rates
SELECT * FROM mdp.system_metrics;

-- access control
SELECT * FROM mdp.privileges;
SELECT * FROM mdp.default_privileges;
```

`active_queries` shows only queries whose `state` is `running`. It includes
`host` (server hostname), `client_ip` (client IP when available), and the legacy
`client` address/worker label. Its `cpu_seconds` and I/O counters are measured
from the start of the current query; `cpu_percent` can exceed 100 because a
session may use several threads. `progress_percent` is DuckDB's progress
estimate (0–100); it is `NULL` when DuckDB cannot estimate progress for that
operator or the query is too short.
`database_sizes` and `table_sizes` scan managed parquet folders; external S3
tables have `size_bytes = NULL`. `system_metrics` returns one current row;
rates are calculated from consecutive samples and unsupported host counters are
`NULL`. The storage, host and ACL views require a superuser.

Compaction has its own views:

```sql
SELECT * FROM mdp.compaction_status;
SELECT * FROM mdp.compaction_tables ORDER BY small_bytes DESC;
SELECT * FROM mdp.compaction_runs ORDER BY started_at DESC LIMIT 20;
SELECT * FROM mdp.compaction_errors ORDER BY occurred_at DESC;
SELECT * FROM mdp.compaction_files
WHERE database_name = 'demo' AND table_name = 'sales';
```

`compaction_status` includes the current phase and totals; `compaction_tables`
shows small/candidate files and pending GC; `compaction_runs` keeps the last 50
runs; `compaction_errors` the last 100 errors. `compaction_files` scans parquet
folders and is intended for incident diagnostics, not for frequent polling.


`waiting_for_client` is true while the session worker is blocked waiting for a
free result slot; `waiting_for_client_seconds` is the current wait duration.
A large value together with a frozen `progress_percent` usually indicates a
suspended portal/result stream (a “zombie” query) that the client is not
consuming. Find it with:

```sql
SELECT session_id, user_name, query, duration_seconds,
       progress_percent, waiting_for_client_seconds
FROM mdp.active_queries
WHERE waiting_for_client
ORDER BY waiting_for_client_seconds DESC;
```

### Suspending idle sessions

Temporary tables live in a separate DuckDB file
`<temp_root>/sessions/<session_id>/session.duckdb`. If a session has not run
a query for longer than `sessions.idle_timeout_seconds` (900 seconds by
default, `0` disables suspension), its process is closed and its memory is
released. The next query starts a new process and reopens the file; temporary
tables are still there.

The session directory is removed when the client disconnects. Directories left
behind by a crash are removed on server start and by periodic cleanup.

### Cancelling a query

Find the running query and cancel it:

```sql
SELECT session_id, user_name, current_query
FROM mdp.sessions
WHERE state = 'running';

SELECT mdp_cancel('<session_id>');
```

The result contains `session_id`, `user_name`, `cancelled`. An idle session
returns `cancelled = false`; an unknown id is `42704`; another user's session
can only be cancelled by a superuser (otherwise `42501`). The cancelled
client receives `57014: canceling statement due to user request`, and the
session stays usable. Over Flight: `client.cancel('<session_id>')`.

## 11. Server state

```python
print(flight.health())
```

```python
{
  "status": "ok", "version": "<server-version>", "uptime_seconds": 125.4,
  "sessions": 1, "catalog_snapshot": 7, "databases": 2,
  "queries": 42, "errors": 1,
  "compaction": {"runs": 4, "tables_compacted": 2, "files_removed": 8,
                 "files_added": 2, "last_run": 1796367327.2},
}
```

## 12. Errors

| SQLSTATE | When |
|---|---|
| `42P01` | table/view not found |
| `42P07` | a table with this name already exists |
| `42501` | permission denied or direct file access blocked |
| `3D000` | database not found / not selected |
| `3F000` | schema not found |
| `0A000` | statement not supported |
| `42601` | syntax error |
| `53300` | session limit exceeded |
| `22023` | invalid resource request (`SET mdp_*`) |
| `57P03` | catalog not ready yet |

## 13. Supported types and functions

Full reference: [sql-reference.md](sql-reference.md) — statements, catalog
commands, the type table (DuckDB → PostgreSQL → Arrow/parquet), and every
DuckDB 2.0.1 function with its restrictions
([DuckDB 2.0 function documentation](https://duckdb.org/docs/2.0/sql/functions/overview)).

In short: all built-in DuckDB 2.0.1 types are covered by the
[type system contract](type-system.md), including the extended types
`HUGEINT`, `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`, `TIMETZ`,
`TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS`/`TIMESTAMPTZ_NS`, `INTERVAL`, `BIT`, `UNION`,
`GEOMETRY` and `VARIANT`; permanent tables accept queued DML, but bulk loading
should use Arrow Flight. File functions are blocked. With the patched riffq wheel,
`TIME`/`INTERVAL` are returned as proper PostgreSQL types; `TIMETZ` uses
PostgreSQL `timetz` and keeps the offset for expressions, views, and managed
CTAS tables. Older parquet tables written before the roundtrip fix may still
contain UTC-normalized values. The conversion may slow `TIMETZ` queries; see
[type compatibility](type-compatibility.md#timetz-offset-preservation).

### Complex types

| DuckDB type | PG port | Flight |
|---|---|---|
| `LIST` / `T[]` | native PostgreSQL array OID by element, e.g. `integer[]` 1007, `text[]` 1009; NULLs preserved; nested lists still `text[]` | native `list` |
| `UUID` | UUID OID **2950** | `string` |
| `HUGEINT` | `numeric` OID **1700** | `decimal128(38,0)` |
| `UHUGEINT` | `mdp.uint16` (OID 1900000011), text | `string` + `mdtpdb.uint16` |
| `BIGNUM` / `VARINT` | `mdp.bignum` (OID 1900000017), text | `string` + `mdtpdb.bignum` |
| `TIME_NS` | `mdp.time_ns` (OID 1900000013), text | `time64[ns]` |
| `TIMETZ` | `timetz` OID **1266** | `string` + `mdtpdb.timetz` |
| `TIMESTAMP_S` / `TIMESTAMP_MS` | `timestamp` OID **1114** | native timestamp unit |
| `TIMESTAMP_NS` | `mdp.timestamp_ns` (OID 1900000015), text | `timestamp[ns]` |
| `TIMESTAMPTZ_NS` | `mdp.timestamptz_ns` (OID 1900000025), text | `timestamp[ns, tz]` |
| `INTERVAL` | `interval` OID **1186** | `month_day_nano_interval` |
| `BIT` | `varbit` OID **1562** | `string` + `mdtpdb.bit` |
| `UNION(...)` | `mdp.union` (OID 1900000019), text JSON | native sparse union |
| `GEOMETRY` | `mdp.geometry` (OID 1900000021), text WKT | `geoarrow.wkb` |
| `VARIANT` | `mdp.variant` (OID 1900000023), text JSON | `string` + `mdtpdb.variant` |
| `STRUCT` | JSON OID **114**; psycopg decodes to `dict` | native `struct` |

`mdp.union` and `mdp.geometry` are generic display types; use
`mdp_get_ddl()` for executable DDL that preserves the native union signature
and geometry type. Extended types need SQL `CREATE TABLE` before Flight
ingestion. Arrays of extended scalar types keep their native DuckDB type in SQL
and `mdp_get_ddl()`, but clients receive them as text arrays (`text[]` /
`list<string>`). See the [type system contract](type-system.md) and
[client type behavior](clients/README.md).
| `MAP` | JSON OID **114**; psycopg decodes to `dict` | native `map` |
| `STRUCT[]` / `MAP[]` | `json[]` OID **199**; list of JSON values | native lists of `struct`/`map` |
| `JSON` | JSON OID **114**; psycopg decodes to `dict` | `string` + extension metadata |

```sql
SELECT [1, 2, 3] AS arr,
       struct_pack(a := 1, b := 'x') AS st,
       map(['k'], [10]) AS mp,
       '{"a": 1}'::JSON AS doc;

SELECT arr[1], len(arr), st.a, mp['k'], json_extract(doc, '$.a') FROM ...;
```

`DESCRIBE` shows the real types (`VARCHAR[]`, `STRUCT(...)`, `MAP(...)`,
`JSON`). PostgreSQL-client SQL accepts both the compact literals (`{'a': 1}`,
`MAP {'k': 1}`) and `struct_pack()`/`map()`; Flight loads the native types.

Managed `CREATE TABLE ... JSON` and CTAS preserve the JSON logical type in the
catalog and Parquet; SQL INSERT/UPDATE validate values as JSON. For Flight
`do_put`, a new table needs the Arrow `arrow.json` extension (`pa.json_()` or
`ARROW:extension:name = arrow.json`) to become JSON; a plain Arrow string
creates `VARCHAR`. Appending plain JSON strings to an existing JSON table is
converted and validated against the target column.

`LIST`/`T[]` columns are returned over PostgreSQL as typed arrays: `boolean[]`
1000, `smallint[]` 1005, `integer[]` 1007, `text[]` 1009, `bigint[]` 1016,
`real[]` 1021, `double precision[]` 1022, `numeric[]` 1231, `timestamp[]` 1115,
`date[]` 1182, `time[]` 1183, `timestamptz[]` 1185, `uuid[]` 2951 and `json[]`
199. PostgreSQL receives the original list element type, not a `text[]`
stringified array. Nested lists use the base array OID and a multidimensional
PostgreSQL array literal. Managed `UUID[]`/`JSON[]` columns validate values on
SQL DML and Flight ingest and keep their logical type in the catalog.

MDTPDB has one string type: unbounded UTF-8 `VARCHAR`. `VARCHAR(n)`, `CHAR`,
`BPCHAR` and `NCHAR` are rejected rather than silently ignoring length or
padding; use `VARCHAR`/`TEXT`/`STRING` for unrestricted strings. `VARCHAR`
maps to PostgreSQL `text` (25) and `text[]` (1009).

## 14. Limitations

- no transactions: `BEGIN`/`COMMIT`/`ROLLBACK` are accepted but do nothing;
- permanent tables accept queued DML (basic INSERT/UPDATE/DELETE); bulk writes
  should still use `do_put`;
- after `overwrite`, old files stay until the next compaction pass;
- `DROP TABLE` on an external table (registered from someone else's folder) does
  not delete the files;
- there is no TTL, but idle sessions are suspended
  (`sessions.idle_timeout_seconds`);
- memory limits are neither reserved nor rebalanced: sessions compete
  first-come-first-served and may overcommit. Without cgroup/Job Object limits
  the server runs in an unsafe mode, and the OS (possibly with OOM) arbitrates;
- `LOCATION` paths are not restricted to an allowed root — trust your
  configuration.
