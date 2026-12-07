# MDTPDB — supported types and functions (SQL reference)

Metadata-Driven Tabular Platform, DuckDB Backend.

> Snapshot: 2026-12-04 · branch `main`, version `0.0.5` · DuckDB **1.5.4** ·
> Python 3.12.10 · Windows.
>
> This document answers the question "what of SQL actually works in MDTPDB".
> It is not about "pure" DuckDB: between the client and the engine there is a
> rewriting layer that changes both the set of allowed statements and the way
> types reach the client.

Related documents:

- [user guide](user-guide.md) — connection, catalog commands,
  data loading, privileges;
- [architecture](arch.md) — how sessions, the catalog and SQL rewriting are arranged;
- [appendix: all DuckDB 1.5.4 functions](functions-appendix.md) — the complete
  list from `duckdb_functions()` with annotations.

---

## 1. Introduction

MDTPDB is an analytical DBMS: metadata lives in a DuckDB catalog
(`data/system.db`), data lives in parquet folders. **MDTPDB has no SQL engine of its own
and no dialect of its own**: SQL is executed by DuckDB 1.5.4 inside the session
process (the version is pinned in `pyproject.toml`). Therefore the types and functions of
DuckDB 1.5.4 are available — but with restrictions added by the wrapper.

### 1.1. Query path

```
psql / psycopg / BI client
   │  PostgreSQL wire
   ▼
riffq (src/mdtpdb/protocols/pg_server.py)
   ├── catalog commands ──► parent process: DuckDB catalog
   │                        (CREATE DATABASE, GRANT, SHOW TABLES, …)
   │  Arrow Flight
   ▼
session process (its own DuckDB 1.5.4, `:memory:` database)
   │  sqlglot: parse → replace catalog tables with read_parquet('<folder>')
   │           → generate SQL back
   ▼
DuckDB 1.5.4 ──► Arrow (`to_arrow_reader`) ──► riffq ──► PostgreSQL wire
```

What follows from this:

1. **Catalog table names are virtual.** `orders` in a query is replaced, before
   execution, with `read_parquet('C:/data/.../orders')`; the path and the file list
   come from the catalog. The user does not need to (and cannot) know the path.
2. **Two different sources of types.** Catalog columns in `pg_catalog`/`information_schema`
   are described by the `_PG_TYPE_OIDS` dictionary from `pg_server.py`, while the columns of
   the query result are derived by riffq from the Arrow schema. These mappings
   do not match (see section 3).
3. **The catalog of commands and transactions exists only on the PG port.** A direct
   Flight call (`get_flight_info`) sends SQL into the same rewrite, but without
   catalog commands, without no-op transactions and without the `mdtpdb.*` system
   views.

### 1.2. Limitations — in brief

| № | Limitation | Details |
|---|---|---|
| 1 | One statement per query, scripts and `;` chains are not supported | 2.2 |
| 2 | Only **temporary** tables can be created; persistent ones — via the catalog and Flight | 2.2, 5.1 |
| 3 | Direct reading of files (`read_parquet`, `read_csv`, …) is blocked | 4.3 |
| 4 | `ATTACH`, `COPY`, `INSTALL`, `LOAD` are forbidden | 2.2 |
| 5 | There are no transactions: `BEGIN`/`COMMIT`/`ROLLBACK` on the PG port are no-ops | 5.1 |
| 6 | `SET search_path` does not affect catalog schema selection | 5.1 |
| 7 | The query is reassembled by sqlglot: some syntax is lost (`EXPLAIN`, `TABLESAMPLE`) | 2.4 |
| 8 | `TIME`/`INTERVAL` are lost on the Arrow → PostgreSQL path; `STRUCT`/`MAP` are returned as JSON text, `LIST` — as `text[]` | 3.4 |
| 9 | User-defined functions and macros cannot be created | 4.5 |

### 1.3. Terms

| Term | Meaning |
|---|---|
| Catalog | MDTPDB metadata: databases, schemas, tables, columns, views, privileges |
| Catalog table | Persistent table: a parquet folder + a catalog entry |
| Temporary table | A table in the session's DuckDB file; it does not get into the catalog and survives a suspension of the process |
| Rewrite | `src/mdtpdb/sql/rewrite.py`: SQL parsing, table substitution, privilege checks |
| Session | A process with its own DuckDB file; it can be suspended and reopened |

---

## 2. Supported statements

The check proceeds in two steps. First `parse_command`
(`src/mdtpdb/catalog/commands.py`) looks for a catalog command — if it finds one,
the parent process executes it. Otherwise `rewrite_sql` compares the sqlglot
node type against a whitelist (`SELECT`, `UNION`, `SHOW`, `DESCRIBE`, `EXPLAIN`,
`SET`, `PRAGMA`, `CREATE`, `DROP`, `INSERT`, `UPDATE`, `DELETE`) and separately
parses `CREATE`/`DROP`/DML. Everything else is rejected with SQLSTATE `0A000`.

### 2.1. Allowed statements

| Statement | Example | Behavior and limitations |
|---|---|---|
| `SELECT` | `SELECT region, sum(amount) FROM events GROUP BY region` | Full DuckDB SELECT: `WHERE`, `GROUP BY`, `HAVING`, `QUALIFY`, `WINDOW`, `ORDER BY`, `LIMIT/OFFSET`, JOIN, subqueries, `PIVOT`/`UNPIVOT`, `FROM t` without `SELECT`. Catalog tables are rewritten |
| `UNION` / `INTERSECT` / `EXCEPT` | `SELECT 1 UNION ALL SELECT 2` | Top-level `UNION` is allowed; the branches are rewritten as usual |
| Subquery in `FROM`, `VALUES` | `SELECT * FROM (VALUES (1),(2)) v(x)` | Works |
| `WITH` (CTE) | `WITH x AS (SELECT 1) SELECT * FROM x` | Supported; CTE names are SQL-scope aware and shadow catalog tables — see 2.1.1 |
| `CREATE TEMP TABLE … AS SELECT` | `CREATE TEMP TABLE top AS SELECT * FROM events` | The sources are rewritten, the target is not. `CREATE TEMP TABLE t (a INT)` is also allowed |
| `CREATE [OR REPLACE] TABLE … AS SELECT` | `CREATE TABLE archive AS SELECT * FROM temp_table` | The session writes parquet via `COPY`, the parent registers the table; `CREATE` on the schema is required. `IF NOT EXISTS` — no-op, `OR REPLACE` — replacement, a repeated name — `42P07` |
| `INSERT` | `INSERT INTO top SELECT * FROM events` | Temporary table only |
| `UPDATE` | `UPDATE top SET amount = 0 WHERE …` | Temporary table only |
| `DELETE` | `DELETE FROM top WHERE …` | Temporary table only |
| `DESCRIBE` | `DESCRIBE orders`, `DESCRIBE SELECT 1` | The target is rewritten, so the schema of a catalog table is visible |
| `SET` | `SET threads = 2`, `SET mdtpdb_memory_limit = '2GB'` | Applied to the session's DuckDB; `SET mdtpdb_*` is handled by the server (5.1) |
| `PRAGMA` | `PRAGMA version` | Only about the DuckDB session, not about the MDTPDB catalog (5.1) |
| `SHOW DATABASES` / `SHOW SCHEMAS` / `SHOW TABLES` | `SHOW TABLES` | Catalog commands, see 2.3 |
| `CREATE ROLE <name>` | `CREATE ROLE analysts` | Superuser only; non-login role |
| `DROP ROLE [IF EXISTS] <name>` | `DROP ROLE analysts` | Superuser only; removes memberships and grants |
| `GRANT <role> TO <user>` | `GRANT analysts TO alice` | Superuser only; role membership |
| `REVOKE <role> FROM <user>` | `REVOKE analysts FROM alice` | Superuser only; role membership |
| `SELECT mdtpdb_alter_default_privileges(…)` | `SELECT mdtpdb_alter_default_privileges('GRANT','TABLES','SELECT','alice')` | The standard default-privileges command, see 2.3.1 |
| `SELECT mdtpdb_import_duckdb('<path>'[, '<database>'])` | `SELECT mdtpdb_import_duckdb('/imports/tpch-sf1.db', 'tpch')` | Superuser only; imports DuckDB base tables into a new parquet database; see [data loading](data-loading.md#4-importing-a-duckdb-database) |
| `SELECT mdtpdb_query('<sql>')` | `SELECT * FROM mdtpdb_query('SELECT … ASOF JOIN …')` | Executes the inner SQL in the session, bypassing DataFusion; rewrite and privileges still apply; see 2.3.2 |
| Catalog commands | `CREATE DATABASE`, `GRANT`, … | See 2.3 |

### 2.1.1. CTE name resolution

CTE names are resolved with SQL scopes. A CTE shadows a catalog table only in
the scope where it is visible; references outside that scope still go to the
catalog.

```sql
-- orders is the CTE, not the catalog table
WITH orders AS (SELECT * FROM archived_orders)
SELECT * FROM orders;

-- the CTE body still rewrites its physical source
WITH recent AS (SELECT * FROM orders WHERE amount > 100)
SELECT * FROM recent;
```

Covered cases:

- **Nested CTE**: an inner `WITH orders AS (...)` shadows an outer CTE with the
  same name only inside its subquery.
- **Recursive CTE**: `WITH RECURSIVE t AS (... FROM t ...)` does not resolve the
  self-reference as a catalog table.
- **Same name in different scopes**: each subquery resolves its own CTE.
- **CTE with a physical table name**: the CTE wins inside its scope; a
  same-named physical table outside is still read from the catalog.
- **Correlated subqueries**: inherited CTE names are recognized in the
  subquery; physical tables are rewritten normally.

### 2.1.2. Diagnostic functions

These scalar functions describe the current connection/session and the server.
They work as normal `SELECT` expressions and are supported by prepared
statements.

| Function | Result |
|---|---|
| `mdtpdb_version()` | MDTPDB version string |
| `mdtpdb_session_id()` | UUID of the current Flight session; creates the session on first call |
| `mdtpdb_current_user()` | authenticated PostgreSQL user |
| `mdtpdb_current_database()` | selected database, or the configured default |
| `mdtpdb_current_schema()` | current schema (`public`) |
| `mdtpdb_uptime_seconds()` | server uptime in seconds |
| `mdtpdb_catalog_version()` | current catalog snapshot version |
| `mdtpdb_is_superuser()` | whether the current user is a superuser |

```sql
SELECT mdtpdb_version();
SELECT mdtpdb_session_id();
SELECT mdtpdb_current_user();

SELECT mdtpdb_version() AS version;
```

The values are per connection/session, so two clients normally get different
`mdtpdb_session_id()` values.

### 2.2. Forbidden statements

| Statement | Error | Comment |
|---|---|---|
| `ATTACH` / `DETACH` | `0A000: statement is not supported: Attach` | Attaching foreign databases |
| `COPY … TO` / `COPY … FROM` | `0A000: statement is not supported: Copy` | File I/O; loading is only via Flight `do_put` |
| `INSTALL` / `LOAD` | `0A000: statement is not supported: Install` | DuckDB extensions are neither installed nor loaded |
| `CREATE TABLE` without `AS SELECT` | `0A000: only CREATE TEMP TABLE … AS SELECT is supported` | Persistent tables — `CREATE TABLE … AS SELECT`, the catalog or `do_put` |
| `CREATE MACRO` / `CREATE INDEX` / `CREATE SEQUENCE` | `0A000: CREATE <kind> is not supported` | — |
| `CREATE VIEW` as ordinary SQL | `0A000: CREATE VIEW is not supported` | But on the PG port `CREATE VIEW` is a catalog command and is allowed (2.3) |
| `INSERT` / `UPDATE` / `DELETE` on a catalog table | `0A000: only temporary tables can be modified` | Catalog tables are read-only |
| `EXPLAIN` / `EXPLAIN ANALYZE` | `0A000: statement is not supported: Command` | sqlglot 30.12 parses `EXPLAIN` as `Command`; see 2.4 |
| `SELECT * FROM read_parquet(…)`, `query(…)`, `glob(…)` and other functions from 4.3 | `42501: function READ_PARQUET() is not allowed` | The full list is in 4.3 |
| `SELECT * FROM 'C:/x.parquet'` | `42P01: relation "public.C:/x.parquet" does not exist` | The path is not a table name |
| `USE`, `CALL`, `ANALYZE`, `VACUUM`, `CHECKPOINT`, `TRUNCATE`, `PREPARE`, `EXECUTE`, `RESET`, `SUMMARIZE` | `0A000: statement is not supported: <node>` | Not in the whitelist |
| `EXPORT` / `IMPORT` | `42601: syntax error` or `0A000` | Not supported |
| `BEGIN` / `COMMIT` / `ROLLBACK` | On the PG port — no-op; on Flight — `0A000: Transaction` | See 5.1 |
| Several statements on a single line | `42601: only one statement per query is supported` | Queries must be split on the client |
| Empty query | `42601: empty statement` | — |

### 2.3. Catalog commands

They are executed **only through the PostgreSQL port** (in `parse_command`); the direct
Flight channel does not know them and rejects them as an unsupported statement.

| Command | What it does | Privileges and notes |
|---|---|---|
| `CREATE DATABASE [IF NOT EXISTS] <name> [LOCATION '<folder>']` | Creates a database; the default folder is `data/<name>`, the schema `public` — immediately | The folder is created on disk |
| `CREATE SCHEMA [IF NOT EXISTS] <name>` | A schema in the current database | — |
| `REGISTER TABLE [db.]schema.name FROM '<folder>' [TAGS ('a','b')]` | Internal syntax of the dialect; through the PG port it is **unavailable** — riffq parses DataFusion queries and rejects `REGISTER` even before MDTPDB. For the user — `CREATE EXTERNAL TABLE` | — |
| `CREATE EXTERNAL TABLE <name> STORED AS PARQUET LOCATION '<folder>'` | Registers a parquet folder as a table; columns are read by `DESCRIBE read_parquet(…, union_by_name = true)`; `STORED AS PARQUET` may be omitted | The folder must exist and contain `*.parquet`; data is not copied; parquet only |
| `CREATE VIEW <name> AS SELECT …` | Stores the view's SQL; when read, it is substituted as a subquery with rewriting | `CREATE` on the schema |
| `DROP TABLE [IF EXISTS] <name>` | Drops a catalog table and its entry | `DELETE`; the files of a managed table are deleted, an external folder is not |
| `DROP VIEW [IF EXISTS] <name>` | Drops a view | `DELETE` |
| `GRANT <privileges> ON [TABLE\|SCHEMA\|DATABASE] <object> TO <user>` | Grants privileges | `SELECT`, `INSERT`, `CREATE`, `DELETE`, `CONNECT`, `ALL`; a grant on an ancestor applies to nested objects |
| `CREATE USER <name> WITH PASSWORD '<password>' [SUPERUSER]` | Creates a catalog user; logs the password redacted | Superuser; password at least 8 characters; new users must change it on first login |
| `ALTER USER [CURRENT_USER\|<name>] WITH PASSWORD '<password>'` | Changes a password; `CURRENT_USER`/`SELF` targets the caller | Own password or superuser; clears the first-login flag |
| `SELECT mdtpdb_alter_default_privileges('<action>', '<kind>', '<privileges>', '<grantee>'[, '<owner>'[, '<schema>']])` | A privileges template for future objects (tables/views or schemas) | `TABLES`: `SELECT`, `INSERT`, `DELETE`, `ALL`; `SCHEMAS`: `USAGE`, `CREATE`, `ALL`; the owner or a superuser can change it; existing objects are not changed. The `ALTER DEFAULT PRIVILEGES` syntax is rejected by DataFusion before MDTPDB |
| `SELECT mdtpdb_query('<sql>')` | `SELECT * FROM mdtpdb_query('SELECT … ASOF JOIN …')` | Executes the inner SQL in the session, bypassing DataFusion; rewrite and privileges still apply; see 2.3.2 |
| `SHOW DATABASES` | List of databases | Column `database_name` |
| `SHOW SCHEMAS` | Schemas of the current database | Column `schema_name` |
| `SHOW TABLES` | Tables of the default schema (`public`) | Column `table_name`; views and temporary tables are not in the list |
| `SELECT mdtpdb_cancel('<session_id>')` | Cancels a query executing in a session | `session_id` from `mdtpdb.sessions`; `cancelled=false` for an idle one; `42704` for an unknown one; someone else's — only a superuser (`42501`) |
| `KILL '<session_id>'` / `SELECT mdtpdb_kill('<session_id>')` | Terminates the session and its DuckDB child | The same ownership/superuser rules as cancel; `42704` for an unknown session; the current session is refused (`55000`) |
| `SELECT * FROM mdtpdb.backup_manifest` | File-level backup manifest | Superuser only; returns catalog, managed parquet files and external URIs; see the [backup guide](backup.md) |
| `SELECT * FROM mdtpdb.active_queries` | Live running queries with CPU, memory and per-query I/O | Own sessions for a regular user; all for a superuser |
| `SELECT * FROM mdtpdb.database_sizes` | Disk size of each database | Superuser only |
| `SELECT * FROM mdtpdb.table_sizes` | Disk size of each managed table (external S3 tables have no known size) | Superuser only |
| `SELECT * FROM mdtpdb.system_metrics` | Latest host CPU, memory, disk and network rates | Superuser only |
| `SELECT * FROM mdtpdb.privileges` | Flat list of grants on catalog objects | Superuser only |
| `SELECT * FROM mdtpdb.default_privileges` | Default privileges for future objects | Superuser only |
| `SELECT * FROM mdtpdb.compaction_status` | Compaction worker state and current table/phase | Superuser only |
| `SELECT * FROM mdtpdb.compaction_tables` | Per-table file sizes and compaction candidates | Superuser only |
| `SELECT * FROM mdtpdb.compaction_runs` | Recent background/manual compaction runs | Superuser only |
| `SELECT * FROM mdtpdb.compaction_errors` | Recent compaction errors by table and phase | Superuser only |
| `SELECT * FROM mdtpdb.compaction_files` | Manifest and pending-delete parquet files | Superuser only; can be I/O-heavy |

### 2.3.1. Default privileges

The standard command is a function:

```sql
SELECT mdtpdb_alter_default_privileges(
    'GRANT', 'TABLES', 'SELECT', 'alice', 'bob', 'public');
```

| Argument | Meaning |
|---|---|
| 1 | `GRANT` or `REVOKE` |
| 2 | `TABLES` (tables and views) or `SCHEMAS` |
| 3 | privileges separated by commas: `'SELECT, INSERT'`, `'ALL'` |
| 4 | grantee (user) |
| 5 | owner of the objects; `''` — the current user |
| 6 | schema; `''` — all schemas of the current database |

Examples:

```sql
-- new tables by bob in public: alice gets SELECT
SELECT mdtpdb_alter_default_privileges(
    'GRANT', 'TABLES', 'SELECT', 'alice', 'bob', 'public');

-- new schemas by bob: alice gets USAGE
SELECT mdtpdb_alter_default_privileges(
    'GRANT', 'SCHEMAS', 'USAGE', 'alice', 'bob', '');

-- revoke the template (previously issued grants remain)
SELECT mdtpdb_alter_default_privileges(
    'REVOKE', 'TABLES', 'SELECT', 'alice', 'bob', 'public');
```

The template is applied when a table, view or schema is created; it does not
affect existing objects. `TABLES`: `SELECT`, `INSERT`, `DELETE`, `ALL`;
`SCHEMAS`: `USAGE`, `CREATE`, `ALL`. The owner or a
superuser can change it (`42501` otherwise). DataFusion rejects the `ALTER DEFAULT PRIVILEGES`
syntax before MDTPDB — use the function.

### 2.3.2. Raw query escape hatch (`mdtpdb_query`)

If DataFusion rejects a query that DuckDB can execute (for example `ASOF JOIN`
with `ON`), run it inside the session:

```sql
SELECT * FROM mdtpdb_query(
    'SELECT * FROM trades t ASOF JOIN quotes q '
    'ON t.symbol = q.symbol AND t.ts >= q.ts'
);
```

- the outer query is parsed by DataFusion, the inner one is not;
- the inner SQL still goes through the normal rewrite, privileges and
  forbidden-function checks;
- double single quotes inside the SQL string (`''`);
- prepared statements are supported;
- this is a read-query parser escape hatch, not a way around catalog limits.

Privileges are enabled as soon as the user has at least one grant:
while there are no grants, access is open (transitional mode). A superuser can
do anything.

### 2.4. Nuances and known defects

1. **CTE names are scope-aware.** A CTE shadows a catalog table only inside its
   SQL scope; nested CTEs, recursive CTEs, same-name CTEs in different scopes
   and correlated subqueries are resolved by `sqlglot.optimizer.scope`. A
   physical table with the same name outside the CTE scope still reads the
   catalog. See 2.1.1.
2. **`EXPLAIN` does not work**, although it is listed among the allowed nodes:
   sqlglot 30.12 parses it as `Command`, and the rewrite responds with `0A000`.
   Look at the query schema via `DESCRIBE`, and at the settings — via
   `SELECT * FROM duckdb_settings()`.
3. **`DROP TABLE` of a temporary table is intercepted by the catalog.** The command
   `DROP TABLE t` goes to `catalog.Drop`, not to the rewrite: for a temporary
   table this is the error "table does not exist", and `DROP TABLE IF EXISTS t`
   will return success without dropping anything. A temporary table lives until the end of the session.
4. **`SHOW ALL`** leads to the internal error `XX000: list index out of
   range`; `SHOW` without an argument — `0A000`. Use `SHOW TABLES`,
   `duckdb_settings()` or `DESCRIBE`.
5. **`TABLESAMPLE n%`** is dropped by sqlglot — the query will silently execute over the whole
   table. `USING SAMPLE` is preserved, but turns into `SYSTEM`.
6. **`ORDER BY … NULLS LAST`** is dropped during generation (for `ASC` this
   matches DuckDB's default behavior, for `DESC` and `NULLS FIRST` it
   does not).
7. **`SELECT … INTO`** is not supported: `42P01`.
8. **Database names come from the catalog, not from DuckDB.** `main.public.orders` will give
   `3D000: database "main" does not exist`, even if the catalog database
   is named differently; use `orders`, `public.orders` or
   `db.schema.orders`.
9. **The query text is reassembled by sqlglot.** Comments are lost,
   `FROM orders` turns into `SELECT * FROM …`, `list(x)` — into
   `array_agg(x)`, identifiers may be re-quoted.
   Exotic syntax may not survive a round-trip.
10. **A temporary table shadows a catalog table** with the same name:
    a single-part name is first looked up among the session's temporary tables.
11. **`SHOW TABLES` shows only the default schema** and does not show
    views; for the other schemas use fully qualified names or `duckdb_*`
    (there — only session objects, see 5.2).
12. **`ASOF JOIN` is unavailable on the PostgreSQL port.** DataFusion inside
    riffq expects `MATCH_CONDITION` for ASOF, while DuckDB uses `ON` with the
    inequality; the statement is rejected before MDTPDB. Use
    `SELECT * FROM mdtpdb_query('… ASOF JOIN …')` (2.3.2) or Arrow Flight.
    The other unusual join forms work through PG: `POSITIONAL`, `SEMI`,
    `ANTI`, `LATERAL`, `NATURAL`, `USING`, `RIGHT`, `FULL` and `CROSS`.
    DuckDB has no `ANY JOIN`.
13. **A `-- comment` after `;` is parsed as a second statement by DataFusion.**
    The PG frontend rejects `SELECT ...; -- note` with `42601: only one
    statement per query is supported` before MDTPDB. Omit the semicolon before
    an inline comment (`SELECT ... -- note`) or use a block comment
    (`SELECT ... /* note */`). This is a frontend/parser limitation, not a
    rewrite error.

---

## 3. Data types

### 3.1. How a type travels the path

A type in MDTPDB has two independent "consumers", and this is the main source of
discrepancies:

```
parquet file
   │  DESCRIBE SELECT * FROM read_parquet('<folder>/**/*.parquet',
   │                                      union_by_name = true)
   ▼
DuckDB type as a string: "DECIMAL(18,4)", "TIMESTAMP WITH TIME ZONE", …
   │  catalog_columns.data_type is VARCHAR, the type is stored as TEXT
   ▼
metadata catalog ──► pg_catalog / information_schema
   │                    _PG_TYPE_OIDS / _pg_type_oid() → OID (or 25)
   ▼
query result: DuckDB → Arrow (to_arrow_reader(5000)) → riffq → PG
              riffq derives the OID in RowDescription from the Arrow type
```

Practical consequences:

- the catalog has **no structural description of the type**: only the string that
  `DESCRIBE` returned. Therefore `DECIMAL(18,4)` in `pg_catalog` looks like
  `numeric` without precision/scale, and `TIMESTAMP WITH TIME ZONE` — like
  `timestamp` (see 3.4);
- the OIDs of catalog columns are computed by `_pg_type_oid()`: the name is uppercased,
  everything after `(` is dropped, then the suffixes
  ` WITH TIME ZONE` / ` WITHOUT TIME ZONE` are stripped; anything not in the dictionary gets
  `25` (`text`);
- the OIDs of result columns are computed by riffq from the Arrow type; its table matches
  `_PG_TYPE_OIDS` for base types, but not for nested ones and not for
  `TIME`/`INTERVAL` (the values themselves are lost, see 3.4).

### 3.2. Type table

The column "PG in `pg_catalog`" is what psql/BI will see in the column description of a
catalog table (the OID from `_PG_TYPE_OIDS`). The column "Arrow" is the type that
DuckDB 1.5.4 returns in Arrow. "Parquet" is what remains after writing and
reading back with the same DuckDB.

| DuckDB | PG in `pg_catalog` (OID) | Arrow | Parquet (write → read) | Note |
|---|---|---|---|---|
| `BOOLEAN` | `boolean` (16) | `bool` | BOOLEAN | — |
| `TINYINT` | `int2` (21) | `int8` | TINYINT | PostgreSQL has no `int1` |
| `SMALLINT` | `int2` (21) | `int16` | SMALLINT | — |
| `INTEGER` | `int4` (23) | `int32` | INTEGER | — |
| `BIGINT` | `int8` (20) | `int64` | BIGINT | — |
| `HUGEINT` | `numeric` (1700) | `decimal128(38,0)` | **DOUBLE** | parquet has no int128: precision is lost already on write |
| `UHUGEINT` | `text` (25) | `decimal128(38,0)` | **DOUBLE** | not in the OID dictionary |
| `UTINYINT` | `int2` (21) | `uint8` | UTINYINT | — |
| `USMALLINT` | `int4` (23) | `uint16` | USMALLINT | — |
| `UINTEGER` | `int8` (20) | `uint32` | UINTEGER | — |
| `UBIGINT` | `int8` (20) | `uint64` | UBIGINT | values > 2^63−1 arrive negative |
| `REAL` | `float8` (701) in the catalog; 700 in the result | `float` | FLOAT | `DESCRIBE` names the type `FLOAT`, therefore 701 in the catalog |
| `FLOAT` (synonym of `REAL`) | `float8` (701); 700 in the result | `float` | FLOAT | see `REAL` |
| `DOUBLE` | `float8` (701) | `double` | DOUBLE | — |
| `DECIMAL(p,s)` / `NUMERIC` | `numeric` (1700) | `decimal128(p,s)` | DECIMAL(p,s) | `p` and `s` are not conveyed in `pg_catalog` |
| `VARCHAR` | `varchar` (1043) | `string` | VARCHAR | — |
| `TEXT` (synonym) | `text` (25), but `DESCRIBE` will return `VARCHAR` | `string` | VARCHAR | the dictionary entry for `TEXT` does not actually trigger |
| `BLOB` | `bytea` (17) | `binary` | BLOB | — |
| `DATE` | `date` (1082) | `date32[day]` | DATE | — |
| `TIME` | `time` (1083) | `time64[us]` | TIME | `NULL` in the PG result (riffq 0.4.1) |
| `TIMETZ` | `time` (1083) | `time64[us]` without a zone | TIME WITH TIME ZONE | the offset is lost; `NULL` in the result |
| `TIMESTAMP` | `timestamp` (1114) | `timestamp[us]` | TIMESTAMP | — |
| `TIMESTAMPTZ` | `timestamp` (1114) in the catalog; 1184 in the result | `timestamp[us, tz=…]` | TIMESTAMP WITH TIME ZONE | the suffix ` WITH TIME ZONE` is stripped in `_pg_type_oid` |
| `TIMESTAMP_S` | `text` (25) | `timestamp[s]` | TIMESTAMP | after parquet — microseconds |
| `TIMESTAMP_MS` | `text` (25) | `timestamp[ms]` | TIMESTAMP | — |
| `TIMESTAMP_NS` | `text` (25) | `timestamp[ns]` | TIMESTAMP_NS | — |
| `INTERVAL` | `interval` (1186) | `month_day_nano_interval` | INTERVAL | `NULL` in the PG result |
| `UUID` | `uuid` (2950) | `string` | UUID | `varchar` (1043) in the result |
| `JSON` | `json` (114) | `string` | JSON | `text` (25) in the result; `json_extract`/`json_type` work |
| `LIST` / `T[]` | `text` (25) | `list<T>` | LIST | `text[]` (1015) in the result: primitives as string elements, nested ones as JSON strings |
| `STRUCT` | `text` (25) | `struct<…>` | STRUCT | JSON text in the result (`text`, 25) |
| `MAP` | `text` (25) | `map<K,V>` | MAP | in the result a JSON object as text (`text`, 25) |
| `ENUM` | `text` (25) | `dictionary<…>` | VARCHAR | lost in parquet; `NULL` in the result |
| `BIT` | `text` (25) | `binary` | VARCHAR | `varchar` in the result |
| `BIGNUM` (`VARINT`) | `text` (25) | opaque-extension | VARCHAR | — |
| `NULL` (type `NULL`) | `text` (25) | `null` | — | result `varchar` + `NULL` |

### 3.3. Catalog columns are stored as text

`catalog_columns.data_type` is a plain `VARCHAR` (`src/mdtpdb/catalog/
duckdb_repository.py`): the catalog stores exactly the string that
`DESCRIBE` returned over parquet. Three things follow from this:

1. **The type in the catalog is not the type in PG.** `INTEGER[]`, `STRUCT(a INTEGER)`,
   `MAP(VARCHAR, INTEGER)`, `ENUM('a','b')` have no entry in
   `_PG_TYPE_OIDS` and are returned as `text` (25).
2. **Type parameters are lost.** `DECIMAL(18,4)` in `pg_catalog` is simply
   `numeric`; `TIMESTAMP_NS` is `text`.
3. **Precision and scale are not restored** when reading
   `information_schema.columns` — riffq returns only the OID and nullable.

### 3.4. Discrepancies worth knowing about

- `TINYINT` → `int2` (21), `UTINYINT` → `int2`, `USMALLINT` → `int4`,
  `UINTEGER`/`UBIGINT` → `int8`: unsigned values live in signed
  PG types. `UBIGINT` greater than 2^63−1 arrives negative: verified,
  `18446744073709551615::UBIGINT` → `-1`.
- `HUGEINT` → `numeric` (1700) and is transmitted exactly, but **is written to parquet
  as `DOUBLE`**: after the folder is registered the column will become `DOUBLE` with a loss of
  precision. `UHUGEINT` — the same plus `text` (25) in the catalog.
- `TIMESTAMPTZ`: `_pg_type_oid` strips ` WITH TIME ZONE` and gets
  `TIMESTAMP` → **1114 in the catalog**, although the actual result is 1184. A BI client
  reading `pg_catalog` will see a timestamp without a zone.
- `REAL`/`FLOAT`: `DESCRIBE` returns `FLOAT`, therefore OID 701
  (`float8`) in the catalog, while the actual values are `float4` and the result OID is 700.
- `TIMESTAMP_S`/`TIMESTAMP_MS` in the catalog are `text` (25); in parquet they
  become `TIMESTAMP` (microseconds). `TIMESTAMP_NS` is preserved.
- `ENUM`, `BIT`, `BIGNUM` in parquet become `VARCHAR`; `UUID` and `JSON`
  preserve the parquet logical type.
- `TIME` and `INTERVAL`: the Arrow types are correct, but riffq 0.4.1 returns
  `NULL` to PG (verified end-to-end on DuckDB 1.5.4 + riffq 0.4.1).
- `STRUCT`/`MAP` literals (`{'a': 1}`, `MAP {'k': 1}`) do not pass
  riffq 0.4.1's PG parser (`SQL parse error`); through Flight they work.
  The constructors `struct_pack(a := 1)` and `map(['k'], [1])` execute on PG,
  and the result arrives as JSON text.
- `TIMETZ` loses the offset already at the Arrow level (`time64[us]` without a zone).
- `UUID`/`JSON` in the result are `varchar`/`text` (1043/25), not `uuid`/`json`.
- `LIST`: primitive arrays are cast to `text[]` (OID 1015), the elements are
  strings (`['1','2','3']`); nested arrays — `text[]` of JSON strings.
  `STRUCT`/`MAP` — JSON text (OID 25); `ENUM` is still `NULL`.
- The conversion is done by `core/pg_types.py`; Flight returns native
  Arrow `list`/`struct`/`map` without losses.
- The `NULL` literal (`SELECT NULL`) has the Arrow type `null` and arrives as
  `varchar`.

### 3.5. What the client actually sees

Verified on `psycopg` through a test riffq server with a result from DuckDB:

| DuckDB type | Value in Python |
|---|---|
| `BOOLEAN` | `bool` |
| integers (`TINYINT` … `BIGINT`, unsigned up to 2^63−1) | `int` |
| `HUGEINT` | `decimal.Decimal` |
| `REAL`, `DOUBLE` | `float` |
| `DECIMAL` | `decimal.Decimal` |
| `VARCHAR`, `UUID`, `JSON` | `str` |
| `BLOB` | `bytes` |
| `DATE` | `datetime.date` |
| `TIMESTAMP` | `datetime.datetime` |
| `TIMESTAMPTZ` | `datetime.datetime` with a zone |
| `TIME`, `INTERVAL` | `None` |
| `LIST` | `str` of the form `'{1,2,3}'` |
| `STRUCT`, `MAP`, `ENUM` | `None` |
| `NULL` | `None` |

`psql` shows everything as text, therefore the losses of `TIME`/`INTERVAL` there look
like empty values rather than an error.

### 3.6. Which types get into catalog tables

A catalog table is described from a parquet folder (`union_by_name = true`,
files may have different sets of columns), therefore its types are the types of the
DuckDB parquet reader:

- base types, `DECIMAL`, `DATE`/`TIME`/`TIMESTAMP`/`TIMESTAMPTZ`,
  `INTERVAL`, `BLOB`, `UUID`, `JSON` are supported;
- nested `LIST`/`STRUCT`/`MAP` are supported by parquet and are read, but in the
  PostgreSQL result they are lost (3.4);
- `HUGEINT`/`UHUGEINT` become `DOUBLE` when written to parquet;
- `TIMESTAMP_S`/`TIMESTAMP_MS` — `TIMESTAMP`, `ENUM`/`BIT`/`BIGNUM` —
  `VARCHAR`;
- **CTAS into a temporary table** preserves the full DuckDB type (`HUGEINT`,
  `ENUM`, nested types), but when returning to the client the riffq losses apply;
- the catalog cannot be "filled" from a temporary table: persistent data
  gets there only via Flight `do_put` (Arrow → parquet) or
  `REGISTER TABLE`/`CREATE EXTERNAL TABLE` over a ready folder.

---

## 4. Functions

### 4.1. What is available

The built-in functions of DuckDB 1.5.4 are available — exactly those listed by
`duckdb_functions()`:

| `function_type` | Rows | Names | What it is |
|---|---:|---:|---|
| `scalar` | 1464 | 616 | scalar; also the operators `+`, `\|\|`, `~~` |
| `aggregate` | 1177 | 88 | aggregates and window functions |
| `macro` | 131 | 118 | built-in SQL macros |
| `table` | 127 | 87 | table functions for `FROM` |
| `table_macro` | 4 | 4 | table macros |
| `pragma` | 45 | 45 | `PRAGMA <name>(…)` |
| **Total** | **2948** | **945** | |

The full list with parameters and return types is in
[functions-appendix.md](functions-appendix.md). There, 48
blocked names (⛔) and 1 unsupported one (⚠️) are also marked.

There are no user-defined functions: `CREATE FUNCTION`/`CREATE MACRO` are forbidden,
although the catalog model has `FunctionMetadata` — there is no SQL command for it.

### 4.2. Categories

The division below is semantic; in `duckdb_functions()` window functions are not
separated, they live in `aggregate`.

| Category | Examples | Particularities in MDTPDB |
|---|---|---|
| Aggregate | `sum`, `avg`, `count`, `min`, `max`, `stddev`, `median`, `quantile_cont`, `approx_count_distinct`, `list`/`array_agg`, `histogram`, `arg_max`, `string_agg`, `bool_and`, `corr` | Work; `list`/`array_agg` return `LIST` — in the PG result this is the string `{…}` |
| Window | `row_number`, `rank`, `dense_rank`, `lag`, `lead`, `ntile`, `percent_rank`, `cume_dist`, `first_value`, `last_value`, `nth_value` | Called with `OVER (…)`; in `duckdb_functions()` they are listed as `aggregate` |
| String | `lower`, `upper`, `length`, `substr`, `concat`, `concat_ws`, `trim`, `lpad`, `replace`, `string_split`, `contains`, `starts_with`, `format`, `md5`, `sha256` | Work; the result is `varchar` |
| Numeric | `abs`, `ceil`, `floor`, `round`, `sqrt`, `pow`, `exp`, `ln`, `log`, `factorial`, `gcd`, `lcm`, `greatest`, `least`, `sign`, `random` | `HUGEINT`/`DECIMAL` are computed exactly, but are lost when written to parquet (3.4) |
| Date/time | `date_trunc`, `date_part`, `date_diff`, `strftime`, `strptime`, `epoch`, `make_date`, `make_timestamp`, `age`, `time_bucket`, `last_day`, `monthname`, `current_date`, `now` | `DATE`/`TIMESTAMP`/`TIMESTAMPTZ` — ok; `TIME`/`INTERVAL` are `NULL` in the result |
| Conditional | `CASE`, `COALESCE`, `nullif`, `greatest`, `least` | `COALESCE` is expression syntax, it is not in `duckdb_functions()`; `nullif` is a macro |
| Regular expressions | `regexp_matches`, `regexp_replace`, `regexp_extract`, `regexp_full_match`, `regexp_split_to_array`, `like_escape`, the operators `~~`/`!~~` | Work on `VARCHAR`; `SIMILAR TO` is syntax |
| JSON | `json_extract`, `json_extract_string`, `json_value`, `json_type`, `json_valid`, `json_keys`, `from_json`, `to_json`, `json_array`, `json_object`, `json_each`, `json_tree`, `json_group_array` | `JSON` is stored as `VARCHAR` in parquet and arrives as `varchar`; some of the `json_*` are macros |
| List/struct/map | `list_transform`, `list_filter`, `list_sort`, `list_aggregate`, `list_contains`, `list_value`, `unnest`, `flatten`, `array_length`, `struct_pack`, `struct_extract`, `map`, `map_extract`, `map_keys`, `map_values`, `cardinality` | Work inside a query; nested values are lost on the way out (3.4) |
| Table | `generate_series`, `range`, `unnest`, `repeat`, `json_each`, `json_tree`, `duckdb_*`, `pragma_*` | Allowed, except the file ones (4.3); `duckdb_*` see only the session, not the catalog |
| Macros | `date_add`, `nullif`, `list_append`, `json_group_array`, `current_database`, `current_schema`, `list_*` aggregates | Built-in SQL macros; you cannot create your own |
| `PRAGMA` | `table_info`, `show_tables`, `database_size`, `version`, `platform` | Relate to the DuckDB session: `PRAGMA table_info('orders')` will return the error "Table with name orders does not exist" |

### 4.3. Blocked functions

`src/mdtpdb/sql/rewrite.py`, the `FORBIDDEN_FUNCTIONS` constant. The check is
by name in **any place of the query**: as a table source
(`SELECT * FROM query(…)`), as a nested call
(`SELECT json_execute_serialized_sql(…)`, `json_serialize_sql(…)`) and for
`PRAGMA enable_profiling` / `PRAGMA enable_logging`. The response is `42501:
function <name>() is not allowed`.

| Category | Names | What it closes |
|---|---|---|
| File reading | `read_parquet`, `parquet_scan`, `read_csv`, `read_csv_auto`, `read_json`, `read_json_auto`, `read_ndjson`, `read_text`, `read_blob`, `read_json_objects`, `read_json_objects_auto`, `read_ndjson_auto`, `read_ndjson_objects`, `sniff_csv`, `glob` | arbitrary files and folder listings |
| Parquet metadata | `parquet_metadata`, `parquet_schema`, `parquet_file_metadata`, `parquet_kv_metadata`, `parquet_bloom_probe`, `parquet_full_metadata`, `add_parquet_key` | reading and modifying any parquet |
| Other DBs | `read_duckdb`, `copy_database`, `import_database` | foreign DuckDB files |
| External pointers | `arrow_scan`, `arrow_scan_dumb`, `pandas_scan` | data from another process's memory |
| Profiles and logs | `enable_profiling`, `enable_logging` | writing files to disk |
| Dynamic SQL | `query`, `query_table`, `json_execute_serialized_sql`, `json_deserialize_sql`, `json_serialize_sql` | executing SQL bypassing the rewrite |
| Extensions | `sqlite_scan`/`sqlite_attach`, `postgres_scan`/`postgres_attach`/`postgres_query`, `mysql_scan`/`mysql_attach`/`mysql_query`, `delta_scan`, `iceberg_scan`/`iceberg_metadata`, `read_xlsx`, `st_read` | autoloading of extensions and external sources |

Additionally, the session process at startup executes
`SET autoload_known_extensions=false` and `SET autoinstall_known_extensions=false`:
an unfamiliar function name no longer pulls an extension from disk or from the network.

### 4.4. Residual risks

- The filter works by a list of names: if the DuckDB image already has an
  extension loaded with a file-reading function under a different name, it must be added
  to `FORBIDDEN_FUNCTIONS` manually.
- User `SET`s change the DuckDB session settings (for example,
  `enable_external_access`), but do not cancel the blocking of file functions and do not
  give access to the catalog bypassing the rewrite.
- `CALL`, `INSTALL`, `LOAD`, `ATTACH`, `COPY` are forbidden at the statement level
  (see 2.2), therefore extensions are neither installed nor loaded.
- The limit on result slots (8 MiB per batch) remains: very wide
  rows must be limited with `LIMIT`/column selection (5.3).

### 4.5. What is absent

- `CREATE FUNCTION`, `CREATE MACRO`, `CREATE AGGREGATE` — forbidden;
  you cannot add your own function to the session.
- Extensions: `INSTALL`/`LOAD` are forbidden.
- `CALL`, prepared expressions (`PREPARE`/`EXECUTE`) — forbidden.
- Functions that read files are unavailable: the names from 4.3 are blocked, and new
  extensions are not autoloaded (`autoload_known_extensions=false`).

---

## 5. Limitations and advice

### 5.1. What is not allowed and what to do instead

| Limitation | Why | What to do |
|---|---|---|
| Persistent tables | `CREATE TABLE` without `TEMP` is forbidden; catalog tables are created only by catalog commands | `CREATE EXTERNAL TABLE`/`REGISTER TABLE` over a ready folder or loading via Flight `do_put` |
| Transactions | The session holds no transactions; on the PG port `BEGIN`/`COMMIT`/`ROLLBACK`/`END`/`ABORT` are intercepted and return an empty result, on Flight — `0A000` | Atomicity is provided by loading (`mode="overwrite"`) and compaction |
| `SET search_path` | The rewrite takes the database and schema from the session context (`database`/`schema` at connection time), and not from `search_path` | Connect with the required `database`/`schema` or write `db.schema.table` |
| `USE` | Not allowed | Same: connection parameters or fully qualified names |
| `EXPLAIN` | sqlglot parses it as `Command` | `DESCRIBE`; the plan — outside MDTPDB |
| `DROP` of a temporary table | Intercepted by the catalog command | A temporary table lives until the end of the session; create it anew in a new session |
| CTE | Resolved by SQL scope; no workaround needed | — |
| `SHOW ALL` | Internal error `XX000` | `SELECT * FROM duckdb_settings()` |
| `PRAGMA table_info('…')` | Looks into the session's DuckDB catalog and fails with "Table with name … does not exist" | `DESCRIBE <table>` |
| Direct file reading | `FORBIDDEN_FUNCTIONS` + `42501` | `CREATE EXTERNAL TABLE` or Flight `do_put` |
| Own functions | `CREATE MACRO`/`CREATE FUNCTION` are forbidden | Express it as a query |

### 5.2. Useless and dangerous functions

- **Blocked (42501):** all functions from 4.3 — `read_parquet`, `read_csv`,
  `read_json`, `glob`, `parquet_metadata`, `read_duckdb`, `query`,
  `query_table`, `json_execute_serialized_sql`, `enable_profiling`,
  `enable_logging`, `arrow_scan`/`pandas_scan`, `sqlite_scan`/`postgres_scan`/
  `mysql_scan`, `delta_scan`/`iceberg_scan`, `read_xlsx`, `st_read`, etc.
  Instead of them — a catalog table or loading via Flight `do_put`.
- **Extension autoloading is disabled** (`autoload_known_extensions=false`,
  `autoinstall_known_extensions=false`): an unknown function will not pull an
  extension from disk or from the network.
- **Misleading** (but safe): `duckdb_tables()`,
  `duckdb_views()`, `duckdb_databases()`, `duckdb_columns()` show
  the **DuckDB session**, not the MDTPDB catalog: catalog tables are not there, but
  temporary ones are. For the catalog — `SHOW TABLES`, `DESCRIBE`,
  `information_schema` (riffq emulation).
- **Misleading:** `duckdb_tables()`, `duckdb_views()`,
  `duckdb_databases()`, `duckdb_columns()` show the **DuckDB session**, not the
  MDTPDB catalog: catalog tables are not there, but temporary ones are. For the catalog —
  `SHOW TABLES`, `DESCRIBE`, `information_schema` (riffq emulation).
- **`PRAGMA database_size`** and similar count the session's memory/files, and not the
  volume of the catalog's data.

### 5.3. Advice on types and results

1. **Cast "fragile" types to portable ones.** `TIME` and `INTERVAL` arrive
   as `NULL`; `STRUCT`/`MAP`/`ENUM` — likewise. An explicit cast helps:
   `CAST(t AS VARCHAR)`, `epoch(t)`, `to_json(s)`.
2. **`UBIGINT`** greater than 2^63−1 is distorted; cast to `VARCHAR` or
   `DECIMAL(38,0)` before returning to the client.
3. **`HUGEINT` in parquet is `DOUBLE`.** If precision is needed, store
   `DECIMAL(38,0)` or a string.
4. **`TIMESTAMPTZ` in `pg_catalog` looks like `timestamp`** (1114). If
   the BI client relies on `pg_catalog`, set the zone in the query itself.
5. **Do not rely on `SELECT *` for nested columns**: `LIST` will arrive as a
   string, `STRUCT`/`MAP` — as `NULL`.
6. **The result is transmitted in batches through shared memory, with an 8 MiB slot**
   (`SLOT_SIZE` in `core/session/sql_session_worker.py`): overly wide
   rows in one batch produce the error "Batch … bytes > slot". Limit the
   fetch (`LIMIT`, column selection).
7. **One query — one statement**: do not add `;` chains.
8. **A temporary table shadows a catalog table** with the same name —
   convenient for substitution, but easy to shoot yourself in the foot.
9. **Check the schema via `DESCRIBE`**, and not via `PRAGMA table_info`.
10. **For resources use `SET mdtpdb_memory_limit`/`SET mdtpdb_threads`.**
    They require the `CONNECT` privilege on the database (or a superuser); memory — not
    less than 64 MiB and not more than the server memory, threads — from 1 to the number of CPUs.
    Ordinary `SET memory_limit`/`SET threads` are also executed (this is DuckDB), but
    they bypass the resource manager: the server re-establishes its values only
    when recalculating the session's share, therefore such a bypass is not recommended.
11. **Do not change settings that the rewrite relies on** (for example,
    `SET enable_external_access = false` will break reading parquet tables in
    the session).

### 5.4. Trust boundaries

The bypasses from previous versions are closed: `query`, `glob`, `parquet_metadata`,
`read_duckdb`, `sniff_csv`, `read_json_objects`, `parquet_*` and other names
from 4.3 now give `42501` anywhere in the query, and extension autoloading
is disabled in the session process. Verified end-to-end: `SELECT * FROM
query('SELECT * FROM read_parquet(…)')` and `SELECT * FROM glob(…)` no longer
read files.

At the same time, the SQL filter is **not a sandbox**: it does not isolate the process, memory and
network, does not restrict user `SET`s and does not protect against errors of
DuckDB itself. Real isolation is a separate OS user, permissions on data
folders and a container; restrict access to the PG port.

---

## 6. References

- [doc/user-guide.md](user-guide.md) — connection, catalog commands, loading
  data via Flight, privileges, session monitoring.
- [doc/arch.md](arch.md) — architecture: session processes, catalog, rewriting
  of SQL, parquet storage.
- [doc/functions-appendix.md](functions-appendix.md) — all 2948 rows of
  `duckdb_functions()` (945 names) with parameters, return types and
  ⛔/⚠️ marks.
- `src/mdtpdb/sql/rewrite.py` — the statement whitelist, `FORBIDDEN_FUNCTIONS`,
  table rewriting and privilege checks.
- `src/mdtpdb/sql/dialect.py` — catalog commands in the sqlglot dialect.
- `src/mdtpdb/catalog/commands.py` — parsing of `CREATE DATABASE/SCHEMA`,
  `REGISTER TABLE`, `CREATE EXTERNAL TABLE`, `CREATE VIEW`, `DROP`, `GRANT`,
  `SHOW`.
- `src/mdtpdb/protocols/pg_server.py` — `_PG_TYPE_OIDS` and `pg_catalog` emulation.
- `src/mdtpdb/storage/folder_parquet.py` — reading columns from a parquet folder.
- `src/mdtpdb/core/session/sql_session_worker.py` — execution in the session,
  `temp_tables`, result slots.

---

## Appendix: how it was verified

- The version and the full list of functions — queries to DuckDB 1.5.4 from `.venv`:
  `duckdb_functions()`; types and the parquet round-trip — on temporary tables
  with `COPY … TO`, `DESCRIBE` and `read_parquet`.
- OIDs of catalog columns — a direct call of `_pg_type_oid()` from
  `pg_server.py` on the strings returned by `DESCRIBE`.
- OIDs and values of result columns — a test riffq server on
  `127.0.0.1`, `handle_query` returns Arrow from DuckDB, the client — `psycopg`.
- Statements — a direct call of `rewrite_sql()` on a prepared catalog
  (SQLSTATE from `RewriteError`).
