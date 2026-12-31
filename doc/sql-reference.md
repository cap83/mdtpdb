# MDTPDB SQL reference

**Engine: DuckDB 2.0.1.**

MDTPDB has no SQL engine or SQL dialect of its own. Queries are executed by
DuckDB 2.0.1 inside the session process. The MDTPDB layer adds catalog
commands, privilege checks, table/view rewriting and `mdp.*` functions and
views. The query path is described in
[Architecture](arch.md#query-path).

This page lists only the commands and MDTPDB functions supported in the current
version. For general SQL syntax and functions, use the DuckDB dialect section
below.

> **Tested clients.** `psql` and JDBC/pgJDBC are mandatory test clients;
> `psycopg` is also used in protocol tests. DBeaver is the only tested GUI/SQL
> UI. Other GUI tools (DataGrip, Navicat, HeidiSQL, TablePlus, BI SQL consoles,
> etc.) are not tested; their compatibility is not guaranteed.

## 1. Catalog and object commands

| Command | Example | Notes |
|---|---|---|
| `CREATE DATABASE [IF NOT EXISTS] <name> [LOCATION '<path>']` | `CREATE DATABASE demo;` | Superuser when users are configured |
| `DROP DATABASE [IF EXISTS] <name>` | `DROP DATABASE demo;` | Owner or superuser; cannot drop the current or last database; catalog and managed data are removed |
| `CREATE SCHEMA [IF NOT EXISTS] <name>` | `CREATE SCHEMA sales;` | Requires `CREATE` on the database |
| `DROP SCHEMA [IF EXISTS] [db.]<name> [CASCADE\|RESTRICT]` | `DROP SCHEMA sales CASCADE;` | Owner or superuser; RESTRICT is the default; CASCADE removes the schema's tables/views and managed data; the `mdp` system schema cannot be dropped |
| `CREATE TYPE [IF NOT EXISTS] <name> AS ENUM ('label', ...)` | `CREATE TYPE mood AS ENUM ('sad', 'ok');` | Named enum type with a PostgreSQL `pg_type`/`pg_enum` identity and automatic array type; always created in the `mdp` system schema; requires `CREATE` on that schema; labels are unique |
| `ALTER TYPE <name> ADD VALUE [IF NOT EXISTS] '<label>' [BEFORE\|AFTER '<label>']` | `ALTER TYPE mood ADD VALUE 'happy' AFTER 'ok';` | Owner or superuser; updates the type and all columns using it |
| `DROP TYPE [IF EXISTS] <name>` | `DROP TYPE mood;` | Owner or superuser; rejected while a table column uses the type |
| `CREATE VIEW <name> AS <select>` | `CREATE VIEW sales.big AS SELECT ...` | Base tables/views must be readable by the creator |
| `CREATE EXTERNAL TABLE <name> STORED AS PARQUET LOCATION '<path>'` | `CREATE EXTERNAL TABLE events STORED AS PARQUET LOCATION '/data/events';` | Requires `CREATE` on the schema; read-only; Hive `key=value` folders become inferred partition columns |
| `REGISTER TABLE <name> FROM '<path>'` | `REGISTER TABLE events FROM '/data/events';` | Registers an existing parquet folder |
| `TRUNCATE TABLE <name>` | `TRUNCATE TABLE sales.orders;` | Fast managed-table reset: writes one empty parquet file, no row scan; requires `DELETE` |
| `DETACH TABLE <name> TO '<path>'` | `DETACH TABLE sales.orders TO '/app/data/archive/orders';` | Superuser: removes the catalog entry and moves the table folder; target must be outside every database folder |
| `ALTER TABLE <name> SET SCHEMA <schema>` | `ALTER TABLE sales.orders SET SCHEMA archive;` | Owner or superuser; requires `CREATE` on the target schema; moves the managed table folder |
| `ALTER TABLE <name> REORDER BY (<columns>) [WAIT [seconds]]` | `ALTER TABLE sales.orders REORDER BY (order_date DESC, id);` | Async layout rewrite; requires `UPDATE`; rewrites managed parquet files in the current schema; see below |
| `ALTER VIEW <name> SET SCHEMA <schema>` | `ALTER VIEW sales.big SET SCHEMA archive;` | Owner or superuser; requires `CREATE` on the target schema; view references stay bound to the old schema |
| `DROP TABLE [IF EXISTS] <name>` | `DROP TABLE sales.copy;` | Requires `DELETE` on the table |
| `DROP EXTERNAL TABLE [IF EXISTS] <name>` | `DROP EXTERNAL TABLE events;` | Alias for `DROP TABLE`; the external folder is not removed |
| `DROP VIEW [IF EXISTS] <name>` | `DROP VIEW sales.big;` | Requires `DELETE` on the view |
| `ALTER TABLE <name> OWNER TO <user_or_role>` | `ALTER TABLE sales.orders OWNER TO alice;` | Owner or superuser only |
| `ALTER VIEW <name> OWNER TO <user_or_role>` | `ALTER VIEW sales.big OWNER TO alice;` | Owner or superuser only |
| `ALTER SCHEMA <name> OWNER TO <user_or_role>` | `ALTER SCHEMA sales OWNER TO alice;` | Owner or superuser only |
| `ALTER DATABASE <name> OWNER TO <user_or_role>` | `ALTER DATABASE demo OWNER TO alice;` | Owner or superuser only |
| `REASSIGN OWNED BY <old_owner> TO <new_owner>` | `REASSIGN OWNED BY alice TO bob;` | Superuser only; moves database, schema, table and view ownership |
| `SHOW DATABASES` / `SHOW SCHEMAS` / `SHOW TABLES` | `SHOW TABLES;` | Catalog listing |
| `CREATE USER <name> WITH PASSWORD '<password>' [SUPERUSER]` | `CREATE USER alice WITH PASSWORD 'initial1';` | Superuser; new users change the password on first login |
| `DROP USER [IF EXISTS] <name>` | `DROP USER alice;` | Superuser; owned objects must be reassigned first (`REASSIGN OWNED`); the current user cannot be dropped |
| `ALTER USER current_user WITH PASSWORD '<password>'` | `ALTER USER current_user WITH PASSWORD 'new';` | Self-service password change; a superuser may target another user |

`CREATE DATABASE` creates the catalog entry and the data folder. `CREATE
SCHEMA`, `CREATE VIEW`, `CREATE EXTERNAL TABLE`, `REGISTER TABLE`,
`DROP EXTERNAL TABLE` and `DROP USER` are available on the PostgreSQL port.
A column declared with an inline `ENUM('a', 'b')` automatically registers a
named catalog type (`enum_<hash>`), so DBeaver and pgJDBC see a native
PostgreSQL enum type. Named enum types are stored in the `mdp` system schema,
so `pg_type.typnamespace`/`udt_schema` is `mdp`; DBeaver DDL uses
`mdp.<type>`. The PG enum OIDs are dynamic catalog OIDs; scalar enum
references use the enum OID and `ENUM[]` uses its generated array OID.

Unsigned DuckDB integers use pguint-compatible PostgreSQL types in `mdp`:
`uint1` for `UTINYINT`, `uint2` for `USMALLINT`, `uint4` for `UINTEGER` and
`uint8` for `UBIGINT` (arrays `_uint1`…`_uint8`). SQL/DDL accepts both the
PostgreSQL names and the native DuckDB names; the server's own script function
returns the DuckDB names. Values are sent as exact decimal text because
standard PostgreSQL clients do not know these custom type OIDs. The types
are always present in `mdp`; `CREATE EXTENSION uint` is neither required nor
executed because MDTPDB emulates the PostgreSQL catalog rather than loading a
PostgreSQL C extension. The names `uint1`, `uint2`, `uint4`, `uint8` and their
`_uint*` array forms are reserved and cannot be used for an ENUM type.

## 2. Queries and data modification

| Command | Example | Notes |
|---|---|---|
| `SELECT` | `SELECT region, sum(amount) FROM sales GROUP BY region` | Full DuckDB `SELECT`: joins, subqueries, CTEs, windows, `QUALIFY`, set operations, `PIVOT`, `UNNEST`, etc. |
| `WITH` (CTE) | `WITH x AS (SELECT ...) SELECT * FROM x` | CTE names shadow catalog tables in their SQL scope |
| `CREATE TEMP TABLE ... AS SELECT` | `CREATE TEMP TABLE top AS SELECT * FROM sales` | Session-local; source tables are rewritten |
| `CREATE TEMP TABLE <name> (<columns>)` | `CREATE TEMP TABLE top (id INT, amount DOUBLE)` | Session-local |
| `CREATE TABLE <name> (<columns>)` | `CREATE TABLE sales.candle (time TIME, open DOUBLE)` | Creates an empty managed table and parquet file; requires `CREATE` on the schema |
| `CREATE [OR REPLACE] TABLE ... AS SELECT` | `CREATE TABLE archive AS SELECT * FROM temp_table` | Writes parquet and registers a catalog table; requires `CREATE` on the schema; an optional `/* mdtpdb_request_id=... */` prefix makes retries idempotent |
| `INSERT` / `UPDATE` / `DELETE` on a TEMP table | `UPDATE tmp SET v = 2 WHERE id = 1` | Native DuckDB DML in the session; no queue/WAL; full DuckDB syntax |
| `INSERT` / `UPDATE` / `DELETE` on a managed table | `UPDATE sales.orders SET status = 'paid' WHERE id = 1` | Async permanent DML; basic subset only; see below |
| `... WAIT [seconds]` | `DELETE FROM sales.orders WHERE id = 1 WAIT 30` | Permanent DML only; temp DML runs synchronously |
| `DESCRIBE` | `DESCRIBE sales;` | Rewritten like a query |
| `SET` | `SET threads = 2;` / `SET mdp_memory_limit = '2GB';` | Low-level DuckDB setting; use `mdp_set_setting()` for durable allowlisted session settings |
| `USE <database>` | `USE analytics;` | Switches the current session database; `USE DATABASE <database>` is also accepted |
| `KILL '<session_id>'` | `KILL '8be7128d-...';` | Terminates a session you own, or any session as superuser |

`USE <database>` changes the current session database for both PostgreSQL and
Flight SQL. The database must exist; the current schema and temporary tables
are kept, no active query/result stream may be running, and object privileges
still apply to every subsequent query. Unqualified names resolve in the new
database; `schema.table` and `database.schema.table` continue to address
objects explicitly. `USE` does not change the connection string or the
default database for other sessions.

One statement per request. Transactions (`BEGIN`/`COMMIT`/`ROLLBACK`) are
accepted as no-ops; they do not provide isolation or rollback, but their
PostgreSQL command tags (`BEGIN`/`COMMIT`/`ROLLBACK`) are preserved for
DBeaver/pgJDBC.

### Two DML paths: temporary tables vs permanent tables

This is the main DML distinction in MDTPDB. The same `INSERT` keyword means
two different execution paths:

| | TEMP table | Managed/catalog table |
|---|---|---|
| Where it runs | in the session process | parent-side writer |
| Syntax | native DuckDB DML | small MDTPDB subset |
| `RETURNING` / `ON CONFLICT` | supported natively | rejected with `0A000` |
| Result | normal DuckDB result | `queued` + `operation_id` |
| `WAIT` | not applicable | supported |
| Durability | session `session.duckdb` | parquet + WAL/catalog |
| Queue/WAL | no | yes |
| Permissions | none (session-local) | `INSERT`/`UPDATE`/`DELETE` |
| Drop at disconnect | yes | no; permanent |

#### A. TEMP tables: native DuckDB DML

Use `CREATE TEMP TABLE` first. DML on that table is ordinary DuckDB SQL and is
executed directly in the session:

```sql
CREATE TEMP TABLE tmp_orders (
    id BIGINT PRIMARY KEY,
    amount DOUBLE
);
INSERT INTO tmp_orders
SELECT id, amount FROM sales.orders WHERE amount > 100;

INSERT INTO tmp_orders VALUES (1001, 250.0);
INSERT INTO tmp_orders VALUES (1001, 300.0)
ON CONFLICT (id) DO UPDATE SET amount = excluded.amount
RETURNING id, amount;

UPDATE tmp_orders SET amount = amount * 1.2 WHERE id = 1001;
DELETE FROM tmp_orders WHERE id = 1001;
```

There is no `WAIT`, no `mdp.dml_queue` entry and no DML WAL for this path.
TEMP tables disappear when the session ends. Use `CREATE TABLE ... AS SELECT`
or Arrow Flight `do_put` to make the result permanent.

#### B. Managed tables: asynchronous permanent DML

Use `CREATE TABLE` (or `CREATE TABLE ... AS SELECT`) for a permanent table.
DML is validated, written to `data/dml.wal`, queued, and executed by one
ordered worker per table:

```sql
CREATE TABLE sales.candle (
    "time" TIME, "open" DOUBLE, "close" DOUBLE,
    low DOUBLE, high DOUBLE, volume BIGINT
);

INSERT INTO sales.candle VALUES ('12:00:00', 1.0, 2.0, 0.5, 2.5, 100);
UPDATE sales.candle SET volume = 101 WHERE "time" = '12:00:00' WAIT 30;
DELETE FROM sales.candle WHERE volume = 0 WAIT 30;

SELECT * FROM mdp.dml_queue;  -- superuser only
```

The client gets `queued`; the row is not necessarily visible immediately.
Use `WAIT` or poll `mdp.dml_queue`.

#### Choosing the path

- For session-local staging, transformations, and DuckDB-specific syntax:
  use `CREATE TEMP TABLE`.
- For DBeaver/JDBC single-row writes and tool compatibility: permanent DML
  is supported, but it is a queue.
- For bulk permanent loads: prefer Arrow Flight `do_put`.
- An unqualified TEMP table shadows a catalog table with the same name for the
  whole session: `SELECT`, `INSERT`, `UPDATE`, `DELETE` and `DROP` follow the
  TEMP table. Use a schema-qualified name (`public.orders`, not `orders`) to
  address the catalog table while the TEMP table exists. Qualified catalog DML
  takes the permanent queue path.

### Permanent DML: queue contract

> **Loading rule.** For any meaningful data load through permanent DML,
> **always batch rows into one `INSERT`** (hundreds to thousands of rows per
> statement). Row-by-row INSERT is supported for tool compatibility only; it
> creates many small parquet files and is slow. The normal bulk-loading path is
> Arrow Flight `do_put`, not DML.

Permanent `INSERT`/`UPDATE`/`DELETE` are validated, written to a binary v2
WAL (CRC32 per record), then accepted into a bounded parent-side queue.
Different tables run on independent workers; one table keeps one worker and
FIFO order. Consecutive `INSERT` jobs for the same table are coalesced into one
parquet file. `dml.group_fsync` optionally groups WAL fsyncs. The client receives immediately:

```text
status        operation_id       kind      message
queued        dml_ab12cd34       update    UPDATE queued
```

### Table layout: `REORDER BY`

`ALTER TABLE <name> REORDER BY (<column> [ASC|DESC] [NULLS FIRST|LAST], ...)`
is a physical table maintenance operation. It reads the managed parquet files,
sorts rows with DuckDB, writes a new parquet file with the configured
compression, and swaps the manifest atomically. It does not change data or
schema. A custom sort key can improve row-group min/max statistics and
compression for queries that filter on that key.

```sql
ALTER TABLE bigdata.public.events_facts
REORDER BY (event_id DESC);

ALTER TABLE bigdata.public.events_facts
REORDER BY (event_id DESC) WAIT 300;  -- block until done
```

- The job goes through the permanent DML queue and WAL. It has `kind=reorder`,
  appears in `mdp.dml_queue`, and is serialized with DML on the same table.
- `WAIT [seconds]` is optional. PostgreSQL returns the normal DML result row;
  Flight SQL Update returns immediately after enqueue unless `WAIT` is present.
- `rows_affected` is the number of rows rewritten.
- Requires `UPDATE` on the table. Views, external/S3 folders, and TEMP tables are
  not supported.
- Partitioned tables are rewritten per active partition; there is no global
  ordering across partitions. Existing partition manifests and row counts are
  preserved.
- The sort key is a one-shot physical layout hint. Later `INSERT`/`UPDATE`/
  `DELETE` and compaction can make files unsorted again; run `REORDER BY` again
  when the layout matters. Duplicate sort-key values have no guaranteed
  relative order.
- DuckDB external sort uses the worker `temp_directory`; a large rewrite needs
  temporary disk space in addition to the old and new table files.

#### Partitioned tables

**Important:** `REORDER BY` is strictly **per partition**. It never merges
partitions and never sorts rows across partition boundaries.

For a partitioned table, the operation handles every active partition
independently:

1. reads all parquet files of that partition;
2. sorts them by the requested `REORDER BY` keys;
3. writes one new sorted parquet file for the partition;
4. atomically replaces that partition's manifest.

All active partitions are leased and committed together. This is a physical
layout change only: partition bounds, partition names and row counts are
preserved. Each non-empty partition becomes one sorted parquet file. Empty or
inactive partitions are skipped.

Example:

```sql
-- table is partitioned by event_date (for example p2026_01, p2026_02, ...)
ALTER TABLE bigdata.public.events
REORDER BY (event_id DESC);
```

This sorts `p2026_01` by `event_id DESC` and `p2026_02` by `event_id DESC`
separately. It does **not** produce a globally sorted table: rows in
`p2026_01` can still interleave with rows in `p2026_02` by `event_id`. A query
that needs global order must still use `ORDER BY`:

```sql
SELECT * FROM bigdata.public.events ORDER BY event_id DESC;
```

If global physical ordering is required, use a non-partitioned table (or
change the partitioning scheme); this command does not repartition data.

### Emergency WAL reset

```sql
SELECT * FROM mdp_dml_wal_reset('RESET');
```

Superuser only. Stops accepting DML, waits for the active job, cancels queued
jobs, archives the old WAL and starts a fresh one. The literal `'RESET'` is
required; this is not a transactional command.

`WAIT` (optionally with a timeout in seconds) uses the same queue and waits for
that job to finish:

```sql
UPDATE sales.orders SET status = 'paid' WHERE id = 1 WAIT 30;
DELETE FROM sales.orders WHERE id = 1 WAIT 30;
```

The queue is deliberately an ingestion-compatibility path, not the preferred
bulk-loading path. For large loads use Arrow Flight (`do_put`): it streams data
without a queue hop, and an optional `request_id` in the command JSON (Python:
`put(..., request_id=...)`) makes retries idempotent and returns the recorded
result. For CTAS use a leading `/* mdtpdb_request_id=job-1 */ CREATE TABLE ...
AS SELECT ...` hint. Reader leases retain managed files while a result stream
is active: DML/compaction may retain old files, and destructive DDL with an
active reader fails or is deferred; retry DDL after the query finishes.
Permanent DML:

- supports basic `INSERT VALUES/SELECT`, `UPDATE` and `DELETE`; catalog tables
  referenced in `WHERE` subqueries/`USING` and qualified target columns are
  rewritten by the catalog rewriter before the per-file worker runs;
- binds `$n` parameters for permanent DML before queueing (DBeaver/JDBC imports);
- batches consecutive `INSERT` jobs for one table into one parquet file
  (`dml.insert_batch_jobs`, default 64; `dml.insert_batch_wait_ms`, default
  250 ms); batching stops at a non-INSERT or a different target table;
- rejects `RETURNING` and `ON CONFLICT` with `0A000`;
- requires `INSERT`, `UPDATE` or `DELETE` on the target table;
- accepts only managed tables with a file manifest; external/S3 tables are
  read-only;
- writes accepted jobs to `data/dml.wal` as binary v2 records (CRC32, fsync)
  before returning `queued`; accepted jobs survive a process crash and are
  replayed at startup; `dml.group_fsync` can batch fsyncs;
- exposes queued, failed and completed jobs through `mdp.dml_queue`;
- does not provide transactions or rollback. `UPDATE`/`DELETE` rewrite only
  the parquet files that contain matching rows, then swap the manifest once;
  the old files remain for compaction/readers. By default a file-level
  prefilter (`dml.file_prefilter=true`) first runs the predicate over
  `read_parquet(..., filename=true)` and passes only matching files to the
  rewrite pass; set it to `false` to force a full per-file scan;
- one worker executes jobs for one table; different tables run in parallel.
  `dml.max_parallel_workers` / `MDTPDB_DML_MAX_PARALLEL_WORKERS` caps the number
  of concurrent table workers (default 4). A table's jobs remain ordered;
- `WAIT` waits for this job to finish, not for unrelated tables; waiting is
  implemented by short status polls, so a long job does not hit the 10-minute
  control-plane RPC timeout;
- known limitation in the current riffq image: bind parameters (`$1`/psycopg
  `%s`) in permanent DML with `WAIT` do not reach binding and produce a SQL
  parse error; use SQL literals or run DML without `WAIT` and poll
  `mdp.dml_queue`;
- the in-memory dispatcher is bounded by `dml.queue_size` /
  `MDTPDB_DML_QUEUE_SIZE` (default 10000);
  when full, new submissions wait instead of losing the job;
- WAL replay is at-least-once for the narrow crash window after a manifest
  update; INSERT/UPDATE/DELETE file names include the operation id to avoid
  duplicate files on replay;
- per-file rewrite writes through `.dml-staging/<operation_id>/`, then commits
  all renames plus the new manifest under the catalog lock.

## 3. Privileges

Object privileges are granted to a user or a role:

```sql
GRANT SELECT ON TABLE demo.public.sales TO alice;
GRANT INSERT ON TABLE demo.public.sales TO alice;
GRANT CREATE ON SCHEMA public TO alice;
GRANT UPDATE ON TABLE demo.public.sales TO alice;
GRANT DELETE ON TABLE demo.public.sales TO alice;
GRANT CONNECT ON DATABASE demo TO alice;
GRANT SELECT ON VIEW demo.public.sales_v TO alice;

REVOKE SELECT ON TABLE demo.public.sales FROM alice;
```

Supported privileges are `SELECT`, `INSERT`, `UPDATE`, `CREATE`, `DELETE`,
`CONNECT` and `ALL`. A grant on a database or schema covers nested objects. A
superuser bypasses grants. A named user with no grants is denied by default.

Views are checked strictly: a grant on a view is not enough if the caller
cannot also read every referenced table/view. The same rule applies to nested
views.

### Ownership

Every database, schema, table and view has an owner. The owner has all
privileges on the object; ownership is independent of `GRANT`.

```sql
ALTER TABLE demo.public.sales OWNER TO alice;
ALTER SCHEMA sales OWNER TO alice;
ALTER DATABASE demo OWNER TO alice;
REASSIGN OWNED BY alice TO bob;
```

`ALTER ... OWNER` is allowed for the current owner or a superuser. The new
owner must be an existing user or role. `REASSIGN OWNED` is superuser-only and
moves all objects owned by the old principal to the new one. Ownership is
visible through `pg_class.relowner`, `pg_namespace.nspowner` and
`pg_database.datdba`.

### Moving objects between schemas

```sql
ALTER TABLE sales.orders SET SCHEMA archive;
ALTER VIEW sales.big_report SET SCHEMA archive;
```

The caller must own the table/view (or be a superuser) and have `CREATE` on the
target schema. Both objects stay in the same database. A managed table's folder
is moved to the new schema; an external/S3 table keeps its existing data path.
Unqualified table references in a view are rewritten to the old schema before
the view moves, and dependent views are updated when a table moves.

### Roles

Roles are non-login privilege groups:

```sql
CREATE ROLE analysts;
GRANT analysts TO alice;
GRANT SELECT ON TABLE demo.public.sales TO analysts;
REVOKE analysts FROM alice;
DROP ROLE analysts;
```

Roles require a superuser to create, drop or assign. Members inherit grants
made to their roles. Nested roles and `SET ROLE` are not supported. See the
[administrator guide](admin-guide.md#roles).

### Default privileges

Use the supported function form; the standard `ALTER DEFAULT PRIVILEGES`
statement is not exposed on the PostgreSQL port:

```sql
SELECT mdp_alter_default_privileges(
  'GRANT', 'TABLES', 'SELECT', 'alice', 'admin', 'public'
);
SELECT mdp_alter_default_privileges(
  'REVOKE', 'TABLES', 'SELECT', 'alice', 'admin', 'public'
);
```

The signature is `(action, kind, privileges, grantee[, owner[, schema]])`,
where `kind` is `TABLES` or `SCHEMAS` and the grantee may be a user or role.

## 4. MDTPDB system functions

These functions are served by MDTPDB, not by DuckDB:

| Function | Result / purpose |
|---|---|
| `mdp_version()` | MDTPDB version |
| `mdp_duckdb_version()` | DuckDB engine version |
| `mdp_session_id()` | current Flight session UUID |
| `mdp_current_user()` | authenticated PostgreSQL user |
| `mdp_current_database()` | selected database or configured default |
| `mdp_current_schema()` | current schema (`public`) |
| `mdp_uptime_seconds()` | server uptime |
| `mdp_catalog_version()` | catalog snapshot version |
| `mdp_is_superuser()` | whether the current user is a superuser |
| `mdp_alter_default_privileges(...)` | manage default privileges |
| `mdp_import_duckdb('<path>'[, '<database>'])` | import a DuckDB file; superuser only |
| `mdp_backup_metadata('<server-path>')` | copy the catalog to a standalone DuckDB file; superuser only |
| `mdp_full_backup('<path>', '<database>'[, ttl_seconds])` | single-database metadata backup plus hardlink snapshots; superuser only |
| `mdp_replication_status()` | replication role, epoch, applied version and last error |
| `mdp_promote_replica([force])` | promote a read-only replica to primary; superuser only |
| `mdp_query('<sql>')` | execute inner SQL with rewrite and privileges still applied |
| `mdp_cancel('<session_id>')` | cancel a running query |
| `mdp_cancel_dml('<operation_id>')` | cancel a queued/running permanent DML job (owner or superuser); returns `operation_id`, `cancelled`, `status`, `error` |
| `mdp_kill('<session_id>')` | terminate a session and its DuckDB child |
| `mdp_set_setting('<name>', '<value>')` | set an allowlisted DuckDB session setting; returns `name`, `previous`, `value` |
| `mdp_get_setting('<name>')` | read an allowlisted DuckDB session setting; returns `name`, `value` |
| `mdp_get_ddl('<object>')` | server-generated DDL for a table/view; returns one `ddl` text column |

The public `mdp_*` functions are also exposed as `pg_proc` rows in the `mdp` schema so DBeaver and other PostgreSQL catalog browsers list them in the Functions folder.

### DDL scripting

`mdp_get_ddl` builds `CREATE TABLE`, `CREATE VIEW` or `REGISTER TABLE` from
the MDTPDB catalog. The object may be unqualified, `schema.object`, or
`database.schema.object`; the current session database/schema is used for
unqualified names. The returned script uses the catalog's DuckDB type names,
so arrays are `INTEGER[]`, `UUID[]`, `JSON[]`, `INTEGER[][]`, and nested
numeric types are not reduced to PostgreSQL metadata names such as `_int4`
or `ARRAY`.

```sql
SELECT mdp_get_ddl('public.sales');
SELECT mdp_get_ddl('main.public.sales') AS ddl;
SELECT * FROM mdp_get_ddl('public.sales') AS ddl;
```

`mdp_script_ddl(...)` is an alias. The function works through PostgreSQL and
Flight SQL. It requires `SELECT` on the object (or ownership/superuser); a
view definition is returned only to a caller allowed to select the view.

DBeaver's PostgreSQL DDL generator writes array types with PostgreSQL internal
names, for example `bools _bool` and `ints _int4`. Those are valid PostgreSQL
aliases, and MDTPDB accepts them in `CREATE TABLE` and `CREATE TEMP TABLE` as
`BOOLEAN[]`, `INTEGER[]`, `TEXT[]`, `TIMESTAMPTZ[]` and the other supported
array types. DBeaver may still drop array element modifiers and extra
dimensions (for example, `DECIMAL(10,2)[]` can become `_numeric`); use
`mdp_get_ddl` when the exact catalog type is required.
Table scripts include columns, `NOT NULL`, partition key, partition
interval/retention policies; existing partition data and rows are not
included. Registered external tables script as `REGISTER TABLE ... FROM ...
[TAGS (...)]`.

### Session settings

`mdp_set_setting` is the supported way to set session options. Most names map
to DuckDB settings; `is_duckdb_explain` is an MDTPDB output option. It works
through both PostgreSQL and Flight SQL, is session-local, and is reapplied if
the session's DuckDB child is reopened. Use `mdp_get_setting` to
read the actual worker value across protocols; `current_setting` is a
DuckDB-level function and its PostgreSQL compatibility view may differ.

```sql
SELECT mdp_set_setting('TimeZone', 'Europe/Moscow');
SELECT mdp_set_setting('default_collation', 'ru');
SELECT mdp_set_setting('default_order', 'DESC');

SELECT mdp_get_setting('TimeZone');
-- name = TimeZone, value = Europe/Moscow
```

Allowed names (case-insensitive):

`TimeZone`, `Calendar`, `default_collation`, `default_null_order`,
`default_order`, `preserve_insertion_order`, `integer_division`,
`ieee_floating_point_ops`, `binary_as_string`, `old_implicit_casting`,
`is_duckdb_explain`.

`is_duckdb_explain` is an MDTPDB output option, not a DuckDB setting. It
defaults to `false` and is stored as a per-session DuckDB variable. It can be
changed with `SET is_duckdb_explain = true` on PostgreSQL or
`mdp_set_setting('is_duckdb_explain', 'true')` on either protocol; `RESET
is_duckdb_explain` restores the default. `mdp_get_setting` returns the
normalized `"true"` or `"false"` value.

Memory/thread limits remain the separate resource API (`SET mdp_memory_limit`,
`SET mdp_threads`). Extension-policy settings cannot be changed by users.

### EXPLAIN output

By default `EXPLAIN` returns a PostgreSQL-style result: one text column named
`QUERY PLAN`, with one row per plan line and `->` for child nodes. DuckDB plan
node names and `extra_info` are preserved. `EXPLAIN ANALYZE` adds actual
time/rows and the `Planning Time` / `Execution Time` summary. Partition pruning
is appended as a `Partition pruning:` section. With `explain_output = 'ALL'`,
the default text output includes labelled `Logical Plan`, `Optimized Logical
Plan` and `Physical Plan` sections.

With `is_duckdb_explain = true`, `EXPLAIN` returns DuckDB's raw
`explain_key` / `explain_value` columns (including the extra
`partition_pruning` row for partitioned tables). Explicit DuckDB `FORMAT`
options (for example `EXPLAIN (FORMAT JSON)`) are passed through as a single
`QUERY PLAN` text value while the option is false.

`EXPLAIN` of permanent `INSERT`/`UPDATE`/`DELETE` is not supported: those
statements run asynchronously through the DML queue. Submit the DML statement
without `EXPLAIN`; after completion, inspect `mdp.dml_queue` and the profile
views (`mdp.query_profiles` / `mdp.query_profile_plan_nodes`) for its
`operation_id`.

> The old `mdtpdb_*` SQL names and `mdtpdb.*` schema were removed; the Python package and `MDTPDB_*` environment variables are unchanged.

System views (selected with `SELECT * FROM mdp.<name>`):

The views are also advertised as PostgreSQL views in `pg_catalog.pg_class`/`pg_views` and `information_schema.tables`/`views`, so object browsers such as DBeaver list them under the `mdp` schema.


```text
sessions, session_metrics, resources, backup_manifest, active_queries,
database_sizes, table_sizes, system_metrics, privileges,
default_privileges, roles, compaction_status, compaction_tables,
compaction_runs, compaction_errors, compaction_files, dml_queue, dml_wal,
query_log, query_profiles, query_profile_stages, query_profile_plan_nodes,
slow_queries, recent_errors
```

`privileges`, `default_privileges`, `roles`, storage, compaction, `dml_queue`,
`dml_wal`, `query_log`, `query_profiles`, `query_profile_stages`,
`query_profile_plan_nodes`, `slow_queries` and `recent_errors` views are superuser-only. `mdp.dml_wal`
reports the number of `append_done`/`compact` failures and the last error, phase
and operation id. `mdp.query_log` exposes the retained SQL query log;
`mdp.query_profiles` and `mdp.query_profile_stages` expose bounded query/stage
profiles; `mdp.slow_queries` and `mdp.recent_errors` expose top slow and recent
failed statements. See [Query log](query-log.md).

## 5. DuckDB SQL dialect

For SQL itself, MDTPDB supports the **DuckDB 2.0.1 dialect**. SELECT
expressions, joins, CTEs, window functions, aggregates, scalar functions,
types and most DuckDB SQL features are passed through to DuckDB, except for
the forbidden operations listed below.

DuckDB 2.0 documentation:

- [DuckDB 2.0 documentation](https://duckdb.org/docs/2.0/)
- [SQL functions overview](https://duckdb.org/docs/2.0/sql/functions/overview)
- [SQL statements](https://duckdb.org/docs/2.0/sql/statements/overview)

Notes when using DuckDB SQL through MDTPDB:

- catalog tables are virtual and are rewritten to parquet reads;
- one statement per request;
- `STRUCT`/`MAP` values are returned as PostgreSQL JSON (OID 114), and their
  arrays as `json[]` (OID 199); `LIST` values use native PostgreSQL array OIDs;
  native DuckDB `JSON` columns use PostgreSQL JSON OID 114;
- Extended DuckDB types are available through SQL DDL, Flight ingestion and
  read, and PostgreSQL text types in `mdp`: `UHUGEINT` → `mdp.uint16`,
  `BIGNUM`/`VARINT` → `mdp.bignum`, `TIME_NS` → `mdp.time_ns`,
  `TIMESTAMP_NS` → `mdp.timestamp_ns`, `TIMESTAMPTZ_NS` → `mdp.timestamptz_ns`, `UNION` → `mdp.union`,
  `GEOMETRY` → `mdp.geometry`, `VARIANT` → `mdp.variant`. `HUGEINT` keeps
  PostgreSQL `numeric`; `TIMETZ` keeps `timetz`; `INTERVAL` keeps `interval`;
  `BIT` keeps `varbit`; `TIMESTAMP_S`/`TIMESTAMP_MS` keep `timestamp`.
  Flight uses native Arrow for temporal, interval, union and geometry types,
  and explicit string extensions for values whose Arrow native form is lossy
  or absent. Arrays of extended scalar types are exposed as `text[]` /
  `list<string>` at protocol boundaries while SQL and `mdp_get_ddl` retain the
  native DuckDB array type. The fixed custom names can be used in DDL as
  `mdp.<name>`; `mdp.varint` is a DDL alias of `mdp.bignum`. `mdp.union` is a
  display type; create UNION columns with the native `UNION(...)` syntax, and
  use `mdp_get_ddl` for executable scripts;
- the full type matrix is in [Type compatibility](type-compatibility.md);
- file-reading functions are not part of the supported dialect, even though
  they exist in DuckDB.

The complete and version-specific function list is in the
[DuckDB 2.0 documentation](https://duckdb.org/docs/2.0/sql/functions/overview).



### DuckDB 2.0 compatibility

MDTPDB 2.0.1 keeps the historical `INTEGER` inference for untyped `NULL`
columns and accepts the old single-arrow lambda syntax alongside the new
`lambda x: ...` form. The following follow DuckDB 2.0 defaults: `~`/`!~` use
partial regular-expression matching, `X'...'`/`B'...'` produce `BLOB`/`BIT`
values, integer `//` and `%` by zero raise an error, and an error in an explicit
transaction aborts it. `TIMESTAMPTZ_NS` is exposed as `mdp.timestamptz_ns`.
Database files created by a DuckDB 2.0 process use storage version 69 and
cannot be opened by DuckDB 1.5; existing catalog files keep their storage
version. See [the DuckDB 2.0 migration guide](https://duckdb.org/docs/2.0/operations_manual/migration).

## 6. Currently forbidden / unsupported

The following are rejected (`42501`, `0A000` or a parser error):

- `ATTACH`, `DETACH`, `COPY`, `INSTALL`, `LOAD`, `EXPORT DATABASE`,
  `IMPORT DATABASE`;
- direct file/table functions: `read_parquet`, `parquet_scan`, `read_csv`,
  `read_json`, `read_text`, `read_blob`, `glob`, `read_duckdb`,
  `read_single_csv_file`, `read_single_json_file`, `read_single_parquet_file`,
  `parquet_page_index`, `sqlite_scan`, `postgres_scan`, `mysql_scan`,
  `delta_scan`, `iceberg_scan` and related metadata functions;
- parser/external-resource functions added by DuckDB 2.0:
  `add_grammar_extension`, `remove_grammar_extension`,
  `create_external_resource`, `register_external_resource`,
  `register_external_resource_type`, `deregister_external_resource`,
  `destroy_external_resource`;
- dynamic SQL: `query`, `query_table`, `json_execute_serialized_sql`;
- profiling/logging functions such as `enable_profiling` and `enable_logging`;
- persistent `CREATE TABLE` without `AS SELECT`, `CREATE MACRO`, and
  user-defined functions;
- multiple statements or scripts in one query;
- transactions with real isolation or rollback;
- direct access to `mdp.*` system views over Flight.

`mdp_query('<sql>')` is the supported escape hatch for DuckDB SQL that would
otherwise be rejected by DataFusion; it still goes through rewrite and
privilege checks.

DuckDB extensions are an administrator-only feature: configure
`duckdb_extensions.enabled` in `server.yaml`; users cannot issue `INSTALL` or
`LOAD`. See [DuckDB extensions](duckdb-extensions.md).

## References

- [User guide](user-guide.md) — connection, catalog and data loading;
- [Architecture](arch.md#query-path) — query path, rewriting and privileges;
- [Administrator guide](admin-guide.md#roles) — roles and operations;
- [Query log](query-log.md) — SQL history, retention and redaction;
- [Data loading](data-loading.md#4-importing-a-duckdb-database) — DuckDB import;
- [DuckDB 2.0 documentation](https://duckdb.org/docs/2.0/).
