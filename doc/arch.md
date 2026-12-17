# MDTPDB — Architecture

Metadata-Driven Tabular Platform, DuckDB Backend.

> Snapshot: 2026-12-17, branch `main`, version `0.4.1`, environment Windows + Python 3.12.
> The document describes the **target architecture** (vision) and **what is already
> implemented** from it. Discrepancies are marked explicitly.

- Repository: `https://github.com/cap83/mdtpdb`
- Version: `0.4.1`
- Stage: **early development**, not for production
- Environment: `.venv`, Python 3.12.10, Windows
- Tests: `372 unit tests passed`; SQL integration suite is opt-in.

---

## 1. Vision

MDTPDB is a Metadata-Driven Tabular Platform, DuckDB Backend, which has **two frontends**:

| Port | Protocol | Purpose |
|---|---|---|
| `pg_port` | Postgres wire | users: queries, BI clients, psql |
| `flight_port` | Arrow Flight | data loading, service calls, in the future — exchange between nodes |

Key decisions:

1. **Postgres is a wrapper over Flight.** The PG frontend does not execute SQL itself: it
   logs into the local Flight server, gets a session and proxies
   queries there. This leaves a single channel for working with data and
   simplifies future distribution: Flight will become the exchange protocol between nodes, and PG —
   the external interface.
2. **Session = process.** A separate process is started for each user
   with its own DuckDB instance (a per-session file). It serves all requests of
   the session and takes the load upon itself.
3. **Data is parquet, metadata is the catalog.** A permanent table is a folder
   with parquet files; this is invisible to the user. In the catalog a table has
   a name, metadata (columns, format, partitions) and a path.
4. **Temporary tables** are created by the user via CTAS and are ordinary
   tables in the session's DuckDB file (they survive suspension of the process);
   DuckDB tables in the session file. They do not get into the catalog and live
   as long as the session lives.
5. **SQL rewriting by the catalog** is performed in the session process: sqlglot
   replaces `db.schema.table` with a read of the parquet path from metadata, and the query
   is executed in the same process.
6. **Privileges** — users, roles, grants on catalog objects.
7. **Metadata catalog** — a separate DuckDB database in the parent process
   of the server, the source of truth. The session process refreshes
   its copy of metadata before every query.

### Target scheme

```
                    ┌─────────────────────────────── parent process ────────────────────────────────┐
   psql/psycopg ──► │  PG listener (riffq)                                                          │
   (pg_port)        │      │ auth by catalog                                                        │
                    │      └──── Flight client ──┐                                                  │
                    │                            ▼                                                  │
   Flight client ──►│  Flight server (flight_port) ──► session manager ──► session process (DuckDB) │
   (data loading)   │                                                      ▲                        │
                    │  catalog: DuckDB (metadata_db) ── Metadata service (ZMQ) ─────┘ catalog snapshot       │
                    └───────────────────────────────────────────────────────────────────────────────┘
                                                                  session process:
                                                                    DuckDB session file
                                                                    sqlglot rewriting
                                                                    temporary tables
```

At the bottom of the page: session processes live separately from the parent, communicate via
queues, shared memory and the metadata service (ZMQ REQ/REP).

---

## 2. What is already implemented

| Component | State |
|---|---|
| Catalog: model, `catalog_*` tables, save/load | **works** |
| Catalog: grants, table location, JSON lists | **works** |
| `ensure_catalog_db` (non-destructive schema bootstrap) | **works** |
| Config with two ports | **works** |
| Server startup: catalog → metadata → both listeners | **works** |
| Bootstrap from env (database, user + password) | **works** |
| Startup from scratch: copying the catalog template | **works** |
| Default database when the catalog is empty | **works** |
| Catalog commands: `CREATE DATABASE/SCHEMA`, `REGISTER TABLE`, `SHOW` | **works** |
| Permanent DML: `INSERT`/`UPDATE`/`DELETE`, `WAIT`, durable binary WAL | **works** (section 6.4) |
| Per-table DML workers with global `max_parallel_workers` | **works** (section 6.4) |
| `TRUNCATE`, `DETACH`, `ALTER TABLE/VIEW ... SET SCHEMA` | **works** (section 4.6) |
| Query progress in `mdp.active_queries` | **works** (section 6.5) |
| Own sqlglot dialect for catalog commands | **works** |
| Arrow Flight: login/query/stream | **works** |
| PG: handshake, auth by catalog, SELECT, CTAS into a temporary table | **works** |
| PG: readable errors, session survives a query error | **works** |
| Temporary tables in the session (CTAS) | **works** |
| SQL rewriting by the catalog in the session | **works** (SQLGate replaced with `sql/rewrite.py`) |
| Privileges: SELECT check by grants | **works** (table/schema/database) |
| `GRANT SELECT ON … TO user` | **works** |
| Default privileges | **works** via `mdp_alter_default_privileges(...)`; the `ALTER DEFAULT PRIVILEGES` syntax is blocked by DataFusion |
| Closing the session on disconnect (`logout`) | **works** |
| Data loading via Flight (`do_put`) | **works** (parquet + registration) |
| Compaction of small parquet files | **works** (background + manual run) |
| Overwrite and data deletion (`mode=overwrite`, `DROP TABLE/VIEW`) | **works** |
| Catalog views (`CREATE VIEW`, inline at query time) | **works** |
| Load privileges (`INSERT`/`CREATE`/`DELETE`) | **works** |
| Session monitoring (`mdp.sessions`, `mdp.session_metrics`) | **works** |
| Session count limit and conditional resource sharing (shares/OS) | **works** |
| Requesting more resources for a session (`SET mdp_*`, `CONNECT` privilege) | **works** |
| `pg_catalog` / `information_schema` for psql clients | **works** (riffq lazy catalog) |
| Health-check and counters (Flight action `health`) | **works** |
| SQL without a result (`DROP`, `SET`) | **works** (empty result, not an error) |
| Authentication on the Flight port | **works** if the catalog has users |
| Cancelling a running query | **works** (`mdp_cancel`, Flight action `cancel`) |
| Suspending idle sessions | **works** (session DuckDB file) |
| Complex types (`LIST`, `STRUCT`, `MAP`, `JSON`) | **works**: Flight — natively; PG — `text[]`, JSON text for STRUCT/MAP, JSON OID 114 for JSON |
| Prepared statements (pgJDBC/DBeaver) | **works**; describe phase without side effects |
| Session TTL | **none** (idle suspension exists) |

---

## 3. Modules

| File | Role |
|---|---|
| `src/mdtpdb/server.py` | entry point: catalog, bootstrap, both listeners, `run`/`stop` |
| `src/mdtpdb/core/config.py` | `ServerConfig`: `host`, `pg_port`, `flight_port`, `metadata_db` |
| `src/mdtpdb/core/paths.py` | `ensure_writable_dir` — clear `StartupError`s |
| `src/mdtpdb/core/errors.py` | `StartupError` |
| `src/mdtpdb/core/logger.py` | `log` (stdout) |
| `src/mdtpdb/core/auth.py` | PBKDF2-SHA256, 200k iterations |
| `src/mdtpdb/core/session/sql_session.py` | `SQLSession`: id, `current_db`, `default_catalog` |
| `src/mdtpdb/core/session/sql_session_worker.py` | worker process, shared memory, slot protocol, suspend/resume |
| `src/mdtpdb/core/session/reaper.py` | suspension of idle sessions, cleanup of orphaned directories |
| `src/mdtpdb/core/dml/queue.py` | binary WAL, per-table DML queues/workers, group fsync |
| `src/mdtpdb/core/views/sessions.py` | Arrow-backed `mdp.*` system views, including active queries |
| `src/mdtpdb/core/pg_types.py` | nested Arrow types → JSON/`text[]` for PG |
| `src/mdtpdb/catalog/metadata.py` | catalog model, grants, dirty tracking, metadata version |
| `src/mdtpdb/catalog/lock.py` | tracked catalog lock: owner, waiters |
| `src/mdtpdb/metadata_service/` | metadata service process, REQ/REP transport, query subset builder |
| `src/mdtpdb/catalog/duckdb_repository.py` | DDL/DML from dataclass, save/load |
| `src/mdtpdb/catalog/sequence_manager.py` | `oid` and `id` (per type) |
| `src/mdtpdb/catalog/service.py` | catalog operations: create database/schema, register a table, SHOW |
| `src/mdtpdb/catalog/commands.py` | parsing of catalog commands (AST → dataclass) |
| `src/mdtpdb/catalog/template.py` | catalog template, copying at startup, schema version |
| `src/mdtpdb/sql/dialect.py` | sqlglot dialect: `REGISTER TABLE`, `SHOW DATABASES/SCHEMAS`, `LOCATION` |
| `tools/build_catalog_template.py` | rebuild the catalog template |
| `src/mdtpdb/protocols/pg/` | PG frontend package: `server.py`/`connection.py`, mixins, parsing helpers |
| `src/mdtpdb/protocols/flight_server.py` | `MdtpFlightServer`, `session-id` middleware |
| `packages/mdtpdb-client` | standalone `mdtpdb_client` package (Flight client) |
| `src/mdtpdb/protocols/flight_client.py` | compatibility re-export of `MdtpFlightClient` |
| `src/mdtpdb/storage/folder_parquet.py` | introspection of the columns of a parquet folder |

---

## 4. Metadata catalog

### 4.1 Model

```
Metadata (root)
└── databases: dict[str, DatabaseMetadata]
    └── schemas: dict[str, SchemaMetadata]
        ├── tables: dict[str, TableMetadata] -> columns: list[ColumnMetadata]
        ├── views: dict[str, ViewMetadata]
        └── functions: dict[str, FunctionMetadata]

Flat in the catalog (catalog_* tables):
  users, roles, role_user, grants — access and privileges
```

All entities are dataclass descendants of `MetadataEntity` (`id`, `oid`,
`owner_oid`). `id` is a local counter per type, `oid` is global.
On load `SequenceManager.sync_*` raises the counters above the maximum
ids, so new objects do not conflict.

Table types are **inferred from the class tree** `MetadataEntity.all()`; there is no separate
registry (this was the cause of a bug: `Metadata.reset()` cleared the registry, and
after loading `save()` silently wrote nothing).

### 4.2 Catalog tables

`catalog_user`, `catalog_role`, `catalog_role_user`, `catalog_grant`,
`catalog_column`, `catalog_table`, `catalog_view`, `catalog_function`,
`catalog_schema`, `catalog_database`.

### 4.3 Types and storage

- scalars: `int → INTEGER`, `str → VARCHAR`, `bytes → BLOB`, `float → DOUBLE`,
  `bool → BOOLEAN`;
- `Optional[...]` and `int | AutoID` are unwrapped to the useful type;
- `list[str]` (`tags`, `partition_columns`) is stored as **JSON text** in
  VARCHAR and parsed back on load; `partition_columns` is currently reserved and
  is not populated by ingest/CTAS/import — external Hive partitions are inferred
  by DuckDB at query time;
- fields with `metadata={"storage": False}` do not get into the DB: `columns`,
  `schemas`, `tables`, `views`, `functions` — this is in-memory navigation.

A table has a **`location`** — the path to the parquet folder. If it is not set, the path
is assembled from the database location (the schema participates in the layout: see section 9).

### 4.4 Privileges

- `UserMetadata`: `name`, `password_hash`, `is_superuser`;
- `RoleMetadata`: `name`;
- `RoleUserMetadata`: the user's membership in a role;
- `GrantMetadata`: `subject_oid` (user or role), `object_kind`
  (`database`/`schema`/`table`/`view`/`function`), `object_oid`, `privilege`,
  `grantable`;
- `DefaultPrivilegeMetadata`: `owner_oid` (creator), `database_oid`,
  `schema_oid` (`0` — all schemas), `object_kind` (`table`/`schema`),
  `subject_oid`, `privilege`, `grantable`. The template is applied at the moment
  of object creation and turns into `GrantMetadata`.

### 4.5 DDL/DML

- `create_table_if_not_exists` — normal startup;
- `create_table` — destructive, tests only;
- `upsert` — `INSERT ... ON CONFLICT(id) DO UPDATE ... WHERE <fields changed>`;
- `ensure_catalog_db` — creates missing tables and adds missing
  columns via `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, deletes nothing;
- `save`/`load` — traversal of `MetadataEntity.all()`, JSON codecs, `resolve_links()`
  after loading.

### 4.6 Catalog commands (DDL)

They are parsed by the project's own sqlglot dialect (`mdtpdb.sql.dialect.MdtpDuckDB`),
executed in the parent process (`CatalogService`); after a change the catalog
is saved and a new snapshot is published for sessions.

```sql
CREATE DATABASE [IF NOT EXISTS] <name> [LOCATION '<path>']
CREATE SCHEMA   [IF NOT EXISTS] <name>
CREATE EXTERNAL TABLE <name> STORED AS PARQUET LOCATION '<folder>'
CREATE VIEW     [<schema>.]<name> AS SELECT ...
DROP TABLE|VIEW [IF EXISTS] [<schema>.]<name>
TRUNCATE TABLE  [<schema>.]<name>
DETACH TABLE    [<schema>.]<name> TO '<path>'
ALTER TABLE|VIEW [<schema>.]<name> SET SCHEMA <schema>
ALTER TABLE|VIEW|SCHEMA|DATABASE <name> OWNER TO <user_or_role>
REASSIGN OWNED BY <old_owner> TO <new_owner>
GRANT <priv> ON [TABLE|SCHEMA|DATABASE] <object> TO <user>
ALTER DEFAULT PRIVILEGES [FOR ROLE <owner>] [IN SCHEMA <schema>]
    GRANT|REVOKE <priv> ON TABLES|SCHEMAS TO|FROM <user>
SHOW DATABASES | SHOW SCHEMAS | SHOW TABLES
```

Privileges: `SELECT`, `INSERT`, `CREATE`, `DELETE`, `CONNECT`, `ALL`; the grant
object is a table, schema or database (`GRANT CREATE ON SCHEMA public TO alice`,
`GRANT CONNECT ON DATABASE analytics TO alice` — also allows requesting resources).

- `CREATE DATABASE` without `LOCATION` creates the folder `data/<name>`; in the new database
  there is a `public` schema right away.
- `CREATE EXTERNAL TABLE` reads the folder (glob `**/*.parquet`, `union_by_name`),
  takes the column names/types/nullable and writes `TableMetadata` + `ColumnMetadata`.
  The data is not copied — only the path remains in the catalog. `STORED AS PARQUET`
  is optional.
  The internal dialect also knows `REGISTER TABLE … FROM …`, but riffq parses queries
  through DataFusion and rejects such a statement — on the PG port only
  `CREATE EXTERNAL TABLE` is available.
- `GRANT … TO user` creates a record in `catalog_grant` (a repeated grant is not
  duplicated; the user must exist); privileges on a table, schema,
  database — by `oid`.
- Default privileges write a template into `catalog_default_privilege`
  (owner/database/schema/object kind/recipient/privilege). When a table,
  view or schema is created, `CatalogService` applies matching templates: it adds
  `GrantMetadata`; `REVOKE` removes only the template, previously issued grants
  remain. As in PostgreSQL, the template does not apply to existing objects.
  The `ALTER DEFAULT PRIVILEGES` parser exists, but the PG frontend (DataFusion inside
  riffq) rejects this syntax before MDTPDB, so on the PG port
  `SELECT mdp_alter_default_privileges(...)` is used.
- `SHOW` responds with a table: `database_name` / `schema_name` / `table_name`.
- `TRUNCATE TABLE` writes one empty parquet file and swaps the manifest; it
  requires `DELETE` and does not scan rows.
- `DETACH TABLE ... TO` is superuser-only: it removes the catalog entry and
  moves the managed folder to an absolute path outside every database.
- `ALTER TABLE|VIEW ... SET SCHEMA` requires ownership (or superuser) and
  `CREATE` on the target schema. A managed table's folder moves with it;
  unqualified view references are rebased and dependent views are updated.
- Errors (duplicate, no folder, no schema, no database) are returned as a PG error.
- Catalog commands are handled by the PG frontend; the Flight path does not execute them
  (except the `do_put` load, which registers the table itself).
- `SELECT mdp_refresh_metadata()` (superuser) explicitly reloads the
  catalog and republishes the snapshot. Normal DDL does not reload.

---

## 5. Publishing metadata between processes

Metadata is kept by a dedicated **metadata service process**. It owns the
canonical in-memory snapshot and exposes one ZeroMQ `REQ/REP` socket on
`127.0.0.1`:

- the parent publishes a new full snapshot after a catalog change;
- every session process sends a `resolve` request for its SQL, user, database
  and schema;
- the service returns only the tables/views referenced by that statement,
  the user's roles and the matching grants;
- a session does not receive the full catalog and does not use
  `mp.Manager`.

The parent keeps the DuckDB catalog connection for persistence, DDL and
backup. Catalog mutations are serialized by one lock, tracked as dirty/deleted
objects, and written by one transactional `save_changes()` call. A normal DDL
does **not** reload the catalog: the in-memory graph is the source of truth and
is published to the service after the transaction. `repository.load()` is used
only at startup and by `SELECT mdp_refresh_metadata()` (superuser).

`MetadataVersion` is a lightweight counter used by health, metrics and backup
metadata. The old in-process `MetadataStore`/`MetadataCache` classes were removed;
the session path uses the metadata service snapshot.


---

## 6. Protocols

### 6.1 Arrow Flight

- `login` (`do_action`): body — optional JSON
  `{"user", "password", "database", "schema"}`. Creates `SQLSessionWorker`
  (process + shared memory) with this context and returns JSON `{session_id, session_token}`.
  If the catalog has users, the login/password pair is mandatory and
  verified — otherwise PG authentication could be bypassed via Flight.
- `logout`: body — `session_id`; closes the session process and frees
  shared memory.
- `get_flight_info` — takes `session-id` and `session-token` from the middleware, passes the SQL to the worker,
  waits for the first batch, returns a ticket.
- `do_get` — serves a `GeneratorStream` for the ticket.
- `do_put` — data loading: the command body is JSON
  `{"database", "schema", "table", "mode"}`; accepts an Arrow stream, writes
  parquet into the table folder, on first appearance registers it in the catalog and
  returns in metadata `{database, schema, table, location, file, rows,
  columns, registered, mode}`. `mode="overwrite"` replaces the manifest (old
  files are later removed by compaction). If the catalog has users,
  `do_put` requires a session (`session-id` + `session-token`) and checks privileges: `CREATE` for a new
  table, `INSERT` for an existing one.
- `health` — JSON with status: version, uptime, number of sessions, catalog snapshot
  version, number of databases, query/error counters, compaction and
  `resources` (memory/cores, session limit, per-session limits).
- `compact` — manual compaction launch: body JSON
  `{"database", "schema", "table", "force"}` (empty body — the whole database).
  `force=true` (default) ignores the `min_files` threshold; returns
  a report per table: `compacted`, `files`, `merged_from`, `merged_to`,
  `bytes_before`, `bytes_after`. With users configured it requires
  a superuser.
- `list_actions` lists `login`, `logout`, `health`, `compact`.

### 6.2 Postgres wire (riffq)

- A connection → one Flight session; it is created on the first non-catalog query
  with the context `{user, database}`; the password obtained during PG authentication
  is passed to Flight-login.
- `handle_auth` verifies the user against the catalog (`verify_password`).
- riffq 0.4.1: `handle_connect` receives `metadata` (user/database/
  application_name), an unknown database is rejected at connection,
  `current_schema()` returns `public`, and DBeaver's query to
  `pg_namespace`/`pg_description` with `::REGCLASS` is executed (in 0.1.10 it failed
  in DataFusion).
- `pg_catalog` and `information_schema` are served by riffq (`catalog_emulation=True`)
  from the live catalog: `databases/schemas/relations/columns` are read from
  the snapshot, DuckDB types are mapped to PostgreSQL OIDs. That is why `psql \dt`,
  `information_schema.tables` and `pg_tables` show the registered
  tables.
- `handle_query` is called by riffq in a single thread, so the body goes to
  a `ThreadPoolExecutor` (`_run_query`): otherwise a long query blocks the other
  connections, including monitoring.
- `handle_query`:
  - catalog commands (`CREATE DATABASE/SCHEMA/VIEW`,
    `CREATE EXTERNAL TABLE`, `DROP`, `GRANT`, `SHOW …`) are executed by
    `CatalogService` in the parent process — they do not reach Flight;
  - queries to `mdp.sessions` / `mdp.session_metrics` are intercepted and
    executed in the parent process over a snapshot of sessions (see 6.3);
  - transaction commands (`BEGIN`/`COMMIT`/`ROLLBACK`/`START TRANSACTION` …)
    are handled locally and return an empty result — the session does not hold
    transactions;
  - everything else is proxied to Flight, where the session rewrites SQL by the catalog;
  - the result table is converted to aligned buffers (`core/arrow_align`):
    IPC repacking for ordinary types and copying of wide ones (decimal128/256) into
    their own buffers. arrow-rs inside riffq rejects buffers aligned
    only to 8 bytes (“pointer … is not aligned”);
  - an error is returned via `callback(("ERROR", code, message),
    is_error=True)`: the worker message in the format `42P01: relation …` is parsed
    into SQLSTATE and text; an exception from `handle_query` breaks the connection worker;
  - when the client disconnects, `logout` is called — the session process is closed.

Verified end-to-end: `select count(*) from trips` (rewritten to
`read_parquet`), `create temp table … as select`, error `42P01`, prohibition of
`read_parquet` → `42501`, denial by grant → `42501`.

Limitations of the current PG layer:

- “the current schema” is not switched: `SET search_path` does not affect
  rewriting, always `default_schema`;
- query cancellation exists (`SELECT mdp_cancel('<session_id>')`), there are no
  timeouts or execution limits.

### 6.3 Session monitoring

Schema `mdp` (system views, read by ordinary SQL):

- `mdp.sessions`: `session_id`, `user_name`, `database_name`,
  `schema_name`, `client`, `started_at`, `state` (`running`/`idle`),
  `current_query`, `last_query`, `queries`, `memory_limit_bytes`, `threads`,
  `resource_mode` (`share`/`os`/`requested`), `requested_memory_bytes`,
  `requested_threads`, `current_query_started_at`, `progress_percent`, `locked_by`,
  `blocked_by`, `lock_state` (`holding`/`waiting`/NULL);
- `mdp.session_metrics`: `session_id`, `read_bytes`, `write_bytes`,
  `read_ops`, `write_ops` — cumulative counters of the session process;
- `mdp.resources`: one row — total memory/cores, `resource_shares`,
  share size, `os` mode limits, `max_sessions`, `active_sessions`,
  `active_queries`;
- `mdp.active_queries`: running queries with duration, CPU/I/O, memory,
  lock state and `progress_percent` (section 6.5);
- `mdp.dml_queue`, `mdp.compaction_*`, `mdp.database_sizes`,
  `mdp.table_sizes`, `mdp.system_metrics`, `mdp.privileges`,
  `mdp.default_privileges`, `mdp.roles`: operational views; storage/privilege
  views require superuser.

The data lives in the parent process, so queries to these tables are
intercepted by the PG frontend (`core.views.sessions.is_system_query`), which puts the
snapshot into Arrow tables, registers them in a separate in-memory DuckDB under
the names `mdp.sessions`, `mdp.session_metrics`, `mdp.resources`,
`mdp.active_queries` and the other operational views, and executes the query
there — that is why `WHERE`, `JOIN`, `ORDER BY` and aggregates work.

Sources:

- session state — `SQLSessionWorker.begin_query/end_query` (`current_query`
  is set before sending the command, reset in the generator's `finally`);
- I/O — `core/proc_io.process_io()`: Windows `GetProcessIoCounters`, Linux
  `/proc/self/io`; the child process updates `mp.Value` after every command;
- `client` — PG passes `ip:port` to Flight-login;
- resources — `assign_session_resources` before the query (see 7.1); the user's
  request — `SET mdp_memory_limit` / `SET mdp_threads`.

Visibility: a superuser sees all sessions, others — only their own
(`server.sessions_snapshot(user)`).


### 6.4 Permanent DML

Permanent `INSERT`/`UPDATE`/`DELETE` are handled by the PG frontend, not by the
read-only session rewrite:

```text
parse_dml(sql) -> DmlSpec -> permission check
    -> binary WAL append + durability barrier
    -> DmlQueue (per-table ordered queues)
    -> per-table worker -> parquet rewrite / ingest -> manifest swap
    -> mdp.dml_queue status
```

The initial response is `queued` with an `operation_id`; `WAIT` (optionally with
seconds) waits for that job. TEMP-table DML stays in the session's native DuckDB
path and never enters this queue.

**WAL format.** `data/dml.wal` is append-only binary v2, not JSONL. Each frame is:

```text
magic     8s   "MDPDML2\0"
version   B    2
type      B    1=enqueue, 2=done
flags     H    0
length    I    payload length
crc32     I    CRC32(payload)
payload   ...  length-prefixed strings, optional int64 timestamps/counts
```

An enqueue payload contains operation id, kind, database/schema/table, user, SQL
text and enqueue time. A done payload contains operation id, status, affected
rows, error code/text and finish time. The WAL stores SQL, not rows; recovery
reparses it. Old JSONL WALs are explicitly rejected.

**Group fsync.** `dml.group_fsync` (or `MDTPDB_DML_GROUP_FSYNC`) is off by
default. When enabled, a background flusher combines concurrent enqueues into one
`fsync`; waiters are acknowledged only after the barrier. The group is bounded by
`group_fsync_window_ms`, `group_fsync_max_records` and
`group_fsync_max_bytes` (YAML or `MDTPDB_DML_GROUP_FSYNC_*`).

**Workers and data.** One table has one ordered worker; different tables run in
parallel, capped by `dml.max_parallel_workers`. The queue capacity
(`dml.queue_size`) counts queued, not running, jobs. INSERT batches produce
`dml-<first_operation_id>.parquet`. UPDATE/DELETE rewrite affected files into
`.dml-staging/<operation_id>/`, then under the catalog lock rename files and
swap the manifest in one step; untouched files are reused. Names are
`dml-<operation_id>-NNNNNN.parquet`, or `-empty.parquet` when all rows are gone.
`mdp.dml_queue` exposes queued/running/succeeded/failed jobs; the WAL is archived
by the superuser reset function.

### 6.5 Query progress

Progress is measured **inside the session child process**, where the DuckDB
connection actually lives:

```text
parent SQLSessionWorker
  ├── mp.Value("i", 0)   query_running
  ├── mp.Value("d", -1)  query_progress
  │
  └── child process
        ├── DuckDB connection: executes SQL
        └── progress watcher thread (100 ms)
              if query_running:
                  conn.query_progress() -> shared Value
```

The child enables DuckDB progress reporting with
`enable_progress_bar=true`, `enable_progress_bar_print=false` and
`progress_bar_time=0`. The watcher writes `-1` while idle and the DuckDB
percentage during execution. The parent's `SQLSessionWorker.status()` maps
`-1`/NaN to `NULL`, clamps the upper value to 100 and includes
`progress_percent` in session snapshots.

When a query references `mdp.active_queries`, the PG frontend builds an Arrow
table from the running sessions, registers it in a parent-side in-memory DuckDB
and executes the system query there. That is why the value is available as a
normal SQL column without an IPC call per client poll.

Progress is a best-effort percentage: it is `NULL` for short queries and
operators where DuckDB has no estimate; updates are roughly every 100 ms and no
history is retained.

### 6.6 Result streaming and portal fetch

`pgwire` already owns the extended-protocol portal: `Execute` carries
`max_rows`, and the portal either returns `PortalSuspended` or
`CommandComplete`. Riffq previously collected every Arrow batch from the
Python C stream before building that response, so a portal asking for its first
200 rows still made the host materialise the whole table.

`riffq-streaming.patch` moves the collection to a bounded worker:
`ArrowArrayStreamReader` is consumed on a dedicated thread (with the GIL
acquired per batch) and feeds a four-batch `tokio` channel. The pgwire row
stream pulls from that channel only as the portal consumes rows. The first page
therefore does not depend on the total result size, and a disconnected client
stops the producer when the receiver is dropped.

The Python PG frontend follows the same rule: `MdtpFlightClient.query_reader()`
returns the Flight stream without `read_all()`, and
`pg.mixins.session._reader()` normalizes and aligns one batch at a time
(`normalize_batch_for_pg`, `aligned_stream_reader`). Previously `_reader()`
called Flight `query()`, whose `reader.read_all()` materialized the whole table
before riffq ever saw the first portal page. Both layers must stay lazy; fixing
only riffq still leaves the server OOM.

The client still has to ask for a page: pgJDBC uses a portal only when
`autoCommit=false` and `fetchSize>0`. DBeaver defaults to auto-commit on, which
sends no row limit; see the large-table note in the user guide.

DBeaver's scrolling may issue a fresh `Parse`/`Bind` (`max_rows=200`, `400`,
`600`, ... while the previous portal is still suspended). For a repeated
same-SQL stream the PG connection starts the new result in a fresh Flight
session and retires the old session asynchronously. This avoids the
timing-dependent cancellation of a suspended DuckDB query on the same
one-query session; cancelling that query could leave a stale `57014` or a
missing schema for the next query. A different SQL still cancels the previous
stream. The tradeoff is that temporary tables/transaction state are not carried
into a repeated scroll query; normal table browsing has none.

The new statement's `Describe` comes before `Execute`. For the same SQL while a
stream is active, `_handle_describe()` returns the cached PG schema instead of
running another `LIMIT 0` query; the following `Execute` cancels the old stream
and starts the new one. Without this schema cache the describe query competes
with the suspended query and can also leave a cancelled state for the new
`Execute`.

DBeaver/pgJDBC pages an unnamed portal inside an explicit transaction. The
stock pgwire `Sync` handler removed that portal after every page; riffq now maps
`BEGIN` to a transaction start and preserves the unnamed portal while the
transaction status is `T`, removing it on `COMMIT`/`ROLLBACK`. Without this the
first page works and the second returns `26000 Portal not found`.

---

## 7. Session and worker

`SQLSessionWorker`:

- per session: `SharedMemory` = 4 slots × 8 MB, name = `session_id`;
- control channels: ZeroMQ `PUSH/PULL` for commands and replies
  (one pair per session);
- `empty_queue` — a small multiprocessing queue used only as a free-slot pool
  for the shared-memory Arrow protocol;
- the process (`spawn`) opens `duckdb.connect(session.duckdb)` — temporary
  tables are stored in the session file, and `CREATE TEMP TABLE` is rewritten into
  a regular `CREATE TABLE` (TEMP is stripped); in the loop:
  waits for a command → asks the metadata service for the query-scoped
  tables/views and grants (**after** receiving the command, so catalog changes
  made while the session was waiting are visible) → collects the names of temporary tables (`duckdb_tables() WHERE database_name =
  current_database()`; the session file) → **rewrites SQL** (`mdtpdb.sql.rewrite`) →
  `execute(...).to_arrow_reader(5000)` → each batch into a free slot
  (uint32 length + Arrow IPC) → the PUSH reply channel;
- end of stream — `None` (there are batches) or `("empty",)` (a command without a
  result: `DROP`, `SET`); an error — `("error", "42P01: text")`;
- session status: `state` (`running`/`idle`), `current_query`, `last_query`,
  `queries`, `current_query_started_at` — under `threading.Lock`, which is
  excluded from pickle; I/O — `mp.Value` (`read/write` bytes and ops),
  updated by the child process after every command;
- progress — `mp.Value` (`mp.Value("d", -1.0)`); the child watcher samples
  `conn.query_progress()` every 100 ms while `query_running` is set; the parent
  maps `-1` to `NULL` (section 6.5);
- prepared statements: riffq calls `handle_query` twice — with
  `do_describe=True` (schema only) and `False` (execution); the describe phase
  returns the schema via `LIMIT 0`/an empty result and **does not execute**
  DDL/DML. Empty results preserve the schema (one zero-row batch), otherwise
  pgwire loses RowDescription;
- `worker.status()` returns a snapshot for `mdp.sessions` / `session_metrics`;
- cancellation: `worker.cancel()` sets `mp.Event`; the child watcher thread, when
  `query_running=1`, calls `conn.interrupt()`, DuckDB raises
  `InterruptException` → the client receives `57014`, the session continues to work.
  If the session is idle, `server.cancel_query()` returns
  `cancelled=false`; the command `SELECT mdp_cancel('<id>')` and the Flight action
  `cancel` check privileges (own session or superuser);
- lifecycle: `SQLSessionWorker` keeps the path
  `<sessions.storage_dir>/<session_id>/session.duckdb`; `suspend()` closes
  the process and frees `SharedMemory`, leaving the file; `ensure_started()`
  starts a new process and reopens the file, so temporary tables
  survive the idle period; `SessionReaper` every
  `max(1, min(30, idle_timeout/4))` seconds suspends sessions with
  `state=idle` and `last_activity` older than `sessions.idle_timeout_seconds`
  (0 — disabled), and also deletes session directories that are not among
  the active ones (after a grace period); at server startup the directory
  `sessions.storage_dir` is cleared entirely.

The parent reads the first element: `None` → “no result”, a tuple → an error with
SQLSTATE in the text, a number → schema and `GeneratorStream`.

A command error **does not kill the session**; `close()` sends `None`, waits for the process,
frees shared memory and deletes the session directory.

Limitations: no TTL (there is idle suspension) and no session pool; there is a limit on
the number of sessions, query cancellation — via `mdp_cancel` / Flight action
`cancel`.

---

### 7.1 Resource manager

`core/resources.py` — “conditional” resource sharing:

- `detect_total_memory()` — Windows `GlobalMemoryStatusEx`, Linux
  `/proc/meminfo`; `detect_cpu_count()` — `os.cpu_count()`;
- `plan_resources()` computes the shares:
  - `resource_shares` (default 5) — how many parts the resources are divided into;
  - memory share: `memory_per_session_mb * MB` or
    `total_memory * memory_fraction / resource_shares` (not less than 64 MiB);
  - core share: `threads_per_session` or `max(1, cpus // resource_shares)`;
  - `os` mode: 80% of memory (as the DuckDB default), cores are shared between active
    queries (`max(1, cpus // active_queries)`);
- `ResourcePlan.limits_for(active_queries, requested_memory, requested_threads)`:
  - `active_queries <= resource_shares` → the share (`mode="share"`);
  - more → `os` mode limits, the actual division is up to the OS;
  - if the user requested memory/cores → `mode="requested"`.

Application:

- `get_flight_info` before every query calls
  `server.assign_session_resources(worker)`: it counts the running queries and
  puts the limits into the worker's `mp.Value`;
- the child process before executing a command applies the changed limits:
  `SET memory_limit='<bytes>B'`, `SET threads=N`;
- Flight `login` under a lock checks `len(workers) >= max_sessions` and throws
  `too many sessions (max N)`; the PG frontend turns this into SQLSTATE `53300`
  and resets the half-open client so the next query can be retried.

Requesting resources by the user:

- `SET mdp_memory_limit = '2GB' | 'auto'`, `SET mdp_threads = N | 0` —
  intercepted by the PG frontend (`parse_resource_setting`), do not reach DuckDB;
- privilege: superuser or a `CONNECT` grant on the database (`ALL` also works);
  otherwise `42501`; values are validated (≥ 64 MiB, ≤ total memory, 1..CPU) —
  otherwise `22023`;
- the request is stored in the session and survives queries; `auto`/`0` return
  automatic mode;
- the effective and requested limits are visible in `mdp.sessions`
  (`memory_limit_bytes`, `threads`, `resource_mode`,
  `requested_memory_bytes`, `requested_threads`), the settings — in
  `mdp.resources` and `health.resources`.

Limitations: shares are not redistributed between sessions, and in `os` mode
memory is not reserved (each session can take up to 80% of RAM — the OS is responsible for that);
there is no separate accounting of actually used memory.

## 8. SQL rewriting and privileges

### Query path

```text
PostgreSQL client (psql, psycopg, BI)
  │ PostgreSQL wire
  ▼
riffq / PG frontend
  ├─ catalog commands ──► parent process: DuckDB catalog
  │                       (CREATE DATABASE, GRANT, SHOW TABLES, ...)
  │ Arrow Flight
  ▼
session process (its own DuckDB 1.5.4)
  │ sqlglot: parse → replace catalog tables/views with read_parquet(...)
  │         → check privileges → generate SQL
  ▼
DuckDB 1.5.4 → Arrow → riffq/PG wire → client
```

Catalog table names are virtual: `orders` is replaced by
`read_parquet('<catalog location>')` before execution. The catalog supplies
the location and file manifest; the client does not see the filesystem path.
Catalog commands and `mdp.*` system views exist on the PostgreSQL port.
Flight can execute the same query rewrite, but it does not provide the PG
catalog commands or transaction no-ops.


`src/mdtpdb/sql/rewrite.py` — what SQLGate was supposed to do earlier, but
is already wired into the session process.

Parsing — by the `MdtpDuckDB` dialect. Allowed statements:

- `SELECT` / `UNION`;
- `CREATE TEMP TABLE … AS SELECT` (a regular `CREATE TABLE` without `AS SELECT` —
  `0A000`);
- `CREATE [OR REPLACE] TABLE … AS SELECT` on the PG port: the session's child process
  itself executes `COPY (select) TO '<tmp>.parquet'` and atomically
  renames the file, the parent only updates the manifest
  (`begin_promotion` / `finish_promotion`) — the data does not pass through
  shared memory and the parent's memory; `IF NOT EXISTS` — no-op, name reuse —
  `42P07`, a `CREATE` grant on the schema is required;
- `DROP` of temporary objects; permanent `INSERT`/`UPDATE`/`DELETE` go through section 6.4;
- `SHOW` / `DESCRIBE` / `EXPLAIN` / `SET` / `PRAGMA`.

Everything else — `0A000`. Direct file reading (`read_parquet`, `read_csv`,
`parquet_scan`, …) is prohibited (`42501`) — bypassing the catalog is closed.

`FORBIDDEN_FUNCTIONS` is checked for **any** call in a query (not only
`FROM`): file readers, parquet metadata, `query`/`query_table` and
`json_execute_serialized_sql` (dynamic SQL), profiling/logs,
`read_duckdb`/`copy_database`, external `*_scan`. Additionally, the session
process disables extension autoloading
(`autoload_known_extensions=false`, `autoinstall_known_extensions=false`),
so that an unknown function name does not pull in file-reading code.

Table rewriting:

- the name is resolved as `<name>`, `<schema>.<name>`, `<db>.<schema>.<name>` by
  the session context;
- if the name is among the session's temporary tables — we leave it alone;
- otherwise we look it up in the catalog and replace it with `read_parquet('<location>')`
  (the alias is preserved; `location` can be computed from the database);
- **all** tables are processed, including JOINs and subqueries;
- if there is no table but there is a view — its SQL is parsed and rewritten
  recursively, then substituted as a subquery `(SELECT …) AS v`.

Errors with SQLSTATE: `3D000` (no database), `3F000` (no schema), `42P01`
(no table), `42501` (no privileges / direct file access), `0A000`
(statement not supported), `42601` (syntax).

Privileges (`PermissionChecker`) are computed from the catalog snapshot
(`users`/`roles`/`role_users`/`grants` are published in `Metadata`):

- superuser — everything;
- otherwise a grant of the required privilege (`SELECT`, `INSERT`, `CREATE`, `DELETE`,
  `CONNECT`, `ALL`) on the object or its ancestor (table → schema → database;
  comparison by `oid`);
- if the user has no grants at all — access is open (transitional mode).

Privileges are also checked on writes: `do_put` (INSERT/CREATE), `DROP`
(DELETE), `CREATE VIEW`/`CREATE TABLE` (CREATE), `compact` (superuser),
`SET mdp_*` (CONNECT on the database).

The legacy `sqlgate` module and its test have been removed: the only implementation of
rewriting is now `sql/rewrite.py`.

---

## 9. Parquet storage

Layout: `<database location>/<schema>/<table>/*.parquet`.
Example: `C:/data/examples/main/yellow_tripdata/*.parquet` → database
`C:/data/examples`, schema `main`, table `yellow_tripdata`. The test dataset
lies outside the repository (on this machine — `C:\code\mdtpdb-data\examples`).

`folder_parquet.describe_parquet` reads columns by the glob
`folder/**/*.parquet` with `union_by_name = true`; `load_parquet_metadata`
returns them as catalog objects.

Data loading (Flight `do_put`):

- table folder: `location` from the catalog or `<database location>/<schema>/<table>`;
- file: `part-<12 hex>.parquet`; it is written **outside the catalog lock** into a temporary
  `.tmp` and atomically renamed (`os.replace`), so that parallel
  loads are not serialized on the write and readers do not see a half-written
  parquet; under the lock — only the manifest update and snapshot publication;
- a new table is registered by the actual columns of the folder;
- a repeated load into the same table adds a file (append); parallel
  appends into one table do not lose files (the manifest is updated from the fresh
  state under the lock);
- `mode="overwrite"` replaces the manifest with one new file (old files
  are removed by compaction);
- `DROP TABLE` deletes the metadata and files of a managed table; it does not touch an external folder
  (a table without a manifest).

Compaction (`storage/compaction.py`):

- a managed table has a `files` manifest (file names inside
  `location`); an empty manifest — the whole folder is read (external table);
- a background thread every `interval_seconds` finds tables where small files
  (`< min_file_size_mb`) are at least `min_files`, and merges them in batches of
  `target_file_size_mb` into `merged-*.parquet`;
- the manifest is replaced atomically (`apply_compaction`), so sessions see
  either the old set of files or the new one — without duplicates;
- old files are deleted after `grace_seconds` (already started queries
  manage to finish reading); cleanup is performed on every pass over the table,
  so leftovers from previous merges are removed even without a new merge;
- manual launch — Flight action `compact` (one table or the whole database); it
  works even with `compaction.enabled: false` and bypasses the `min_files` threshold,
  but respects `grace_seconds`;
- external tables without a manifest are not compacted: replacing the set of files
  would not be atomic.

---

## 10. Startup and configuration

`config/server.yaml`:

```yaml
metadata_db: data/system.db
metadata_template: config/catalog_template.duckdb
default_db_name: main
default_db_path: data/main
host: 0.0.0.0
pg_port: 5432
flight_port: 8815
compaction:
  enabled: true
  interval_seconds: 60
  min_file_size_mb: 32
  min_files: 4
  target_file_size_mb: 128
  grace_seconds: 300
  defer_if_dml_pending: true
dml:
  queue_size: 10000
  insert_batch_jobs: 64
  insert_batch_wait_ms: 250
  max_parallel_workers: 4
  group_fsync: false
  group_fsync_window_ms: 5
  group_fsync_max_records: 256
  group_fsync_max_bytes: 8388608
sessions:
  max_sessions: 8
  resource_shares: 5
  memory_fraction: 0.8
  memory_per_session_mb: 0
  threads_per_session: 0
```

Loading (`ServerConfig.load`): defaults when the file is absent, validation of types
and of the port range, support for the old `port` key (mapped to `flight_port`).

Startup order (`MdtpServer.__init__`):

1. `ResourceManager` — determines memory/cores and computes session limits;
2. `MetadataServiceProcess` (ZMQ REQ/REP) after the catalog is loaded;
3. check/create the catalog directory;
4. **if the catalog file is missing — it is copied from the template**
   (`config/catalog_template.duckdb`; it is rebuilt by
   `tools/build_catalog_template.py`);
5. `duckdb.connect(metadata_db)`;
6. `ensure_catalog_db` (creates tables, adds columns),
   `ensure_meta_table` (schema version), check “the catalog is not newer than the server”;
7. `load_metadata`;
8. `bootstrap_from_env`: database — from `MDTPDB_DB_NAME`/`MDTPDB_DB_PATH`, otherwise from
   `default_db_name`/`default_db_path`, but only if the catalog is empty; user —
   from `MDTPDB_USER`/`MDTPDB_PASSWORD`; save;
9. `refresh_metadata` (re-read and publish the snapshot);
10. `MdtpFlightServer` (bind), `MdtpPostgresServer` (bind), `CatalogService`;
11. `run`: the compaction thread starts (if enabled), Flight — in
    a separate thread, PG — in the main one (riffq blocks and handles
    signals itself); `stop` stops compaction, shuts down Flight and closes
    the catalog.

Authentication: as long as the catalog has no users, login is open (a warning
is written to the log). As soon as a user is created (for example,
`MDTPDB_USER`/`MDTPDB_PASSWORD` on the first start), password verification is enabled.

Verified on a clean catalog: the server copied the template, created the `main` database
in `data/main`, brought up both ports; via psycopg passed `CREATE DATABASE`,
`CREATE SCHEMA`, `REGISTER TABLE` (20 columns from the `yellow_tripdata` folder),
`SHOW DATABASES/SCHEMAS/TABLES`, and after a restart everything remained in the catalog.

---

## 11. Environment and Windows limitations

- `.venv` Python 3.12.10; `pip install -e .` works from the metadata.
- Versions: duckdb 1.5.4, pyarrow 24.0.0, numpy 2.5.5, sqlglot 30.12.0,
  pytest 9.1.1, riffq 0.4.1, PyYAML 6.0.4. pandas 3.0.3 is optional
  (`pip install -e ".[examples]"`).
- `riffq 0.4.1` has a cp312 wheel only for Windows; on Linux there is no cp312 wheel,
  so the Dockerfile builds it from sdist in a separate Rust stage,
  and the release CI installs Rust before `pip install .`.
- For manual PG testing `psycopg 3.3.9` is installed (it is not part of the project
  dependencies).
- DSH sandbox:
  - `pip install` fails on private temporary directories — one-time
    full access is needed;
  - `multiprocessing.Manager()` uses named pipes, which
    the sandbox blocks — **the server starts only outside the sandbox**;
  - `pytest tmp_path` creates directories with private permissions unavailable
    to the restricted token — `tests/conftest.py` has its own `workdir` fixture
    inside the project;
  - otherwise the tests work in the sandbox.

### Deployment limitations

- one server process and one catalog file; there is no horizontal scaling or
  failover;
- catalog and parquet data may live on one or separate local folders; the
  current standalone server does not coordinate multi-node backup; cover every
  mounted data folder in the backup;
- Docker needs `--shm-size=1g` for more than one concurrent session;
- the container runs as uid/gid `10001`; `/app` is writable for tests, so a
  production deployment can make the code read-only and run tests separately;
- the Windows all-users installer registers one service instance and keeps its
  data in `%ProgramData%\MDTPDB`.


---

## 12. Tests

`372 unit tests passed`; the SQL integration suite is opt-in:

- `tests/unit/catalog/test_metadata.py` — types from the class tree, catalog
  roundtrip (JSON lists, grants, location), the “save after load” regression,
  PRIMARY KEY, absence of navigation fields in DDL;
- `tests/unit/catalog/test_commands.py` — parsing of catalog commands (including
  `CREATE VIEW`, `CREATE TABLE … AS SELECT`, `DROP`, `GRANT … ON SCHEMA`,
  `ALTER DEFAULT PRIVILEGES`), ordinary SQL is not intercepted,
  roundtrip of `REGISTER TABLE`/`CREATE DATABASE` in the dialect;
- `tests/unit/catalog/test_service.py` — creating a database/schema, registering a
  parquet table (columns, paths), Arrow loading (`ingest`: new file,
  append, overwrite, missing database), parallel ingest (the manifest does not
  lose files), views, `DROP` (metadata + data), load privileges,
  duplicates, `SHOW`, default privileges (application, `REVOKE`, schema, owner
  privileges);
- `tests/unit/catalog/test_template.py` — catalog template, copying at
  startup, schema version;
- `tests/unit/core/test_config.py` — defaults, two ports, legacy `port`,
  port/YAML/host errors, the `sessions` block (values, ranges, type);
- `tests/unit/core/test_resources.py` — resource shares, `os` mode when
  exceeded, requested limits, per-session minimum, unknown memory,
  `parse_size`, parsing of `SET mdp_*`, `format_bytes`;
- `tests/unit/core/test_reaper.py` — suspension of an idle session (an active one is not
  touched), deletion of orphaned directories, full storage cleanup;
- `tests/unit/core/test_pg_types.py` — STRUCT/MAP → JSON, nested MAPs,
  NULL, primitive lists → `text[]`, string lists unchanged;
- `tests/unit/protocols/test_pg_default_privileges.py` — parsing of
  `mdp_alter_default_privileges(...)`, owner/schema, errors of the form;
- `tests/unit/protocols/test_pg_cancel.py` — parsing of
  `SELECT mdp_cancel('<id>')` (including `SELECT * FROM ...`), rejection for
  other SQL;
- `tests/unit/protocols/test_pg_settings.py` — client `SET`s
  (`application_name`, `extra_float_digits`, `SET TIME ZONE`) do not go to
  DuckDB, while ordinary `SET threads`/`SET mdp_*` are not intercepted;
- `tests/unit/core/test_sessions_view.py` — recognition of system queries,
  schema of empty tables, JOIN/FILTER over `mdp.sessions`, the form of I/O metrics;
- `tests/unit/core/test_dml_queue.py` — bounded queue, INSERT batching,
  WAL recovery/reset, binary v2 framing, old-JSON rejection, group fsync and
  per-table parallelism;
- `tests/unit/catalog/test_commands.py` / `test_service.py` — `TRUNCATE`,
  `DETACH`, schema moves, ownership/`CREATE` checks and dependent-view updates;
- `tests/unit/core/test_sessions_view.py` also covers `progress_percent`;
- `tests/unit/core/test_arrow_align.py` — decimal128 alignment (including
  nullable), preservation of the schema of an empty result and of ordinary columns;
- `tests/unit/sql/test_rewrite.py` — table rewriting (qualifications, JOIN,
  CTAS, temporary ones), prohibition of files/statements, privilege checks, SQLSTATE;
- `tests/unit/storage/test_folder_parquet.py` — introspection of a parquet folder,
  errors of an empty/missing folder;
- `tests/unit/storage/test_compaction.py` — merging of small files, manifest,
  `min_files` threshold, `grace`, refusal on a stale manifest, skipping
  external tables, manual launch (`force`, unknown table, database selection).

### SQL regression tests

The end-to-end SQL suite lives in `tests/integration_sql`. It is skipped by
default and runs only with `MDTPDB_TEST_RUN=1` against a disposable server:

```bash
tests/integration_sql/run_sql_tests.sh
```

The runner builds a fresh image, starts a temporary container, runs the suite
and removes the container. On Windows use `run_sql_tests.ps1`. The suite covers
catalog DDL, CTAS, cross-database queries, views, grants/revokes, roles,
default privileges, comments, prepared statements and DuckDB-specific SQL
(CTE, windows, `QUALIFY`, semi/anti joins, `UNNEST`, `PIVOT`).

Function and operator coverage is generated from `duckdb_functions()` by
`tools/build_function_coverage.py`. The manifest classifies all 2,948 DuckDB
function overloads (945 names), checks 35 blocked names and executes 1,190
simple scalar/aggregate signatures with `LIMIT 0` plus an operator matrix.
Details: [`tests/integration_sql/README.md`](../tests/integration_sql/README.md).

The fast unit suite remains separate: `372 unit tests passed`; the SQL integration suite is opt-in and runs separately.

---
Integration testing of PG+Flight was performed manually (see section 6.2).

---

## 13. Nuances and defects

### Fixed in this iteration

| # | Before | After |
|---|---|---|
| P0-1 | `Metadata.reset()` cleared the registry → `save()` after `load()` wrote nothing | no registry, types from `MetadataEntity.all()`; a regression test added |
| P0-3 | a command error in the worker did `break` and hung the client | the error is passed as a tuple, the session keeps living; the error text reaches the client |
| P1-1 | `metadata={"storage": False}` was ignored, `tags`/`partition_columns` broke the type | the flag is honored, lists are JSON |
| P1-3 | `MetadataEntity` was registered as a type → a garbage table | the table is not created (10 tables, not 11) |
| P1-7 | a debug JSON dump of the catalog to stdout on every query | removed |
| P2-1 | `values()` with an unimported `fields` | the method is removed |
| — | PG: `BEGIN` from psycopg broke the worker | transaction commands are handled locally |
| — | PG: Flight buffers were not accepted by arrow-rs | the result goes through IPC |
| — | startup from scratch: the catalog was not created, there was no database | catalog template + default database |
| — | catalog DDL was absent | `CREATE DATABASE/SCHEMA`, `REGISTER TABLE`, `GRANT`, `SHOW` + own dialect |
| P1-9 | `folder_parquet.py`: the branch with subfolders failed | the module is rewritten: glob `**/*.parquet`, `union_by_name`, clear errors |
| P0-2 | SQL went to DuckDB without rewriting, files were accessible | `sql/rewrite.py`: rewriting of all tables, statement allowlist, prohibition of `read_parquet`/`read_csv`/… |
| P0-4 | SQLGate: only the first table, no JOIN | replaced with `sql/rewrite.py` (JOIN, subqueries, CTAS); the legacy module removed |
| P1-4 | sessions were not closed | `logout` on PG disconnect, `close()` stops the process and frees shared memory |
| — | the privilege check in the session did not see users (they were not in the snapshot) | `users`/`roles`/`role_users`/`grants` are published in `Metadata` |
| — | privileges were only a structure | `GRANT SELECT … TO user` + check during rewriting (`42501`) |
| — | data could only be registered from a ready folder | Flight `do_put`: parquet + registration + append |
| — | psql/BI did not see the catalog | `pg_catalog`/`information_schema` via the riffq lazy catalog |
| — | there was no health-check or metrics | Flight action `health`, query/error counters |
| — | `DROP`/`SET` in a session were a “no result” error | the `("empty",)` marker → empty result |
| — | small loads accumulated files | a background worker merges them into `merged-*.parquet`; the manifest gives an atomic swap |
| P1-8 | the Flight port could be bypassed without a password | `login` requires a login/password pair when the catalog has users |
| P1-16 | `do_put` did not check privileges | `CREATE` for a new table, `INSERT` for an existing one; a session is required |
| P1-15 | there was no overwrite/deletion | `mode="overwrite"` and `DROP TABLE/VIEW` (the data of a managed table is deleted) |
| P1-17 | views did not get into `pg_catalog` and were not executed | `CREATE VIEW`, inline substitution at query time, `kind=view` in the catalog |
| P1-13 | grants only on a table | `GRANT … ON SCHEMA/DATABASE`, privileges `INSERT/CREATE/DELETE/ALL` |
| — | a catalog change “while the session was asleep” was not picked up | the snapshot is refreshed after receiving a command, not before waiting |
| — | `sum(bigint)` (decimal128) crashed the riffq worker with an alignment panic | `core/arrow_align` copies wide buffers into aligned ones; IPC for the rest |
| — | a long query blocked all PG connections (riffq calls the handler in a single thread) | `handle_query` goes to a `ThreadPoolExecutor` |
| — | `REGISTER TABLE` did not pass the riffq parser (DataFusion) | the user syntax is `CREATE EXTERNAL TABLE … LOCATION` |
| — | there was no session monitoring | `mdp.sessions` / `mdp.session_metrics`, process I/O, current query |
| — | there was no session count limit | `sessions.max_sessions`, error `53300`, the slot is freed on logout |
| — | there were no memory/core limits per session | `ResourceManager` + `SET memory_limit`/`SET threads` in the worker |
| — | resource division was fixed by `max_sessions` | shares (`resource_shares`), on excess — `os` mode |
| — | it was impossible to request more resources | `SET mdp_memory_limit` / `SET mdp_threads`, `CONNECT` privilege, visible in monitoring |
| — | parallel loading was serialized on the parquet write | writing outside the catalog lock (`.tmp` + `os.replace`), manifest under the lock |
| — | `os` mode gave every session all cores (96 threads for 12 cores) | `threads = max(1, cpus // active_queries)` |
| — | a repeated query after a login refusal failed | the client is reset, the next query logs in again |

### Remaining

| # | Where | Issue | Priority |
|---|---|---|---|
| P1-2 | `duckdb_repository.py` | `list[ColumnMetadata]`/`dict` are not supported (currently cut off by the storage flag) | P1 |
| P1-5 | `sql_session_worker.py` | full catalog snapshot before every query | P1 |
| P1-6 | `metadata.py` | snapshot publication is not atomic (fine while there is one writer) | P1 |
| P1-10 | session / `service.py` | the path from the catalog (and `LOCATION`) is not restricted to an allowed root | P1 |
| P1-11 | `service.py` | `CREATE DATABASE` without `LOCATION` creates the folder relative to the CWD (`data/<name>`) | P1 |
| P1-12 | `sql_session_worker.py` | `SET search_path` does not affect the rewriting schema (always `default_schema`) | P1 |
| P1-14 | `server.py` | the session count limit is added; idle is closed by the reaper, there is no TTL | P1 |
| P1-18 | `storage/compaction.py` | cleanup of old files happens only during compaction passes: with the background disabled and no manual runs, leftovers remain | P1 |
| P1-19 | `storage/compaction.py` | external tables (without a manifest) are not compacted; `merged-*` and `part-*` are not distinguished by policy | P1 |
| P1-20 | `storage/compaction.py` | one worker per server: large tables are processed sequentially, without priorities | P1 |
| P1-21 | `service.py` | after `overwrite`, old files remain until the nearest compaction pass | P1 |
| P1-22 | `protocols/pg/` | views have no columns in `information_schema.columns` (they are not stored) | P1 |
| P1-23 | `service.py` | a grant cannot be issued on a view directly (only on a table/schema/database) | P1 |
| P1-24 | `service.py` | `DROP TABLE` of an external table deletes only metadata — the data in someone else's folder remains (intentional) | P2 |
| P1-25 | `sessions_view.py` | a PG connection without queries is not visible: the Flight session is created on the first SQL | P1 |
| P1-26 | `sql_session_worker.py` | `state`/`current_query` change at command boundaries, not per batch | P2 |
| P1-27 | `proc_io.py` | I/O metrics are per process as a whole, without a breakdown by query | P2 |
| P1-28 | `resources.py` | shares are not redistributed: an idle session does not give up its share | P1 |
| P1-29 | `resources.py` | there is no accounting of actually used memory; the limit is only the process's `memory_limit` | P2 |
| P1-30 | `resources.py` | in `share` mode cores (`cpu // shares`) may be idle under partial load | P2 |
| P1-31 | `flight_server.py` | a session occupies a slot while the connection is open, even without queries | P2 |
| P1-32 | `server.py` | requested resources remain in effect until `auto`/reconnect, there is no time limit on the “upgrade” | P2 |
| P1-33 | `server.py` | `os` mode does not reserve memory: several sessions can request more than RAM in total | P1 |
| P2-4 | `sqlgate/sql_gate.py` | the legacy module and test removed | — |
| P2-8 | `tests/.../test_metadata.py` | the destructive test on the live `data/system.db` replaced with in-memory | — |
| P2-10 | `pyproject.toml` | no `[build-system]`; the protocol description updated | P2 |

---

## 14. Roadmap

**Phase 1 — foundation (done).**
Metadata catalog (model, grants, location), config with two ports,
“from scratch” startup (catalog template, default database), catalog commands
(`CREATE DATABASE/SCHEMA`, `REGISTER TABLE`, `SHOW`) in a custom sqlglot dialect,
PG listener with auth, PG → Flight proxying, worker resilience,
tests.

**Phase 2 — sessions and catalog in execution (done).**

- session context (`user`, `database`) via Flight login, `logout` on
  disconnect;
- SQL rewriting by the catalog in the session process (JOIN, CTAS, temporary
  tables), statement allowlist, prohibition of direct file access;
- privilege check by `catalog_grant` + the `GRANT SELECT … TO user` command;
- errors with SQLSTATE.

Remaining from phase 2: `SET search_path`, grants on
schema/database via SQL.

**Phase 3 — data and compatibility (done).**

- data loading via Flight (`do_put` → parquet + registration, append);
- `pg_catalog`/`information_schema` via the riffq lazy catalog (`psql \dt`);
- health-check and counters (Flight action `health`);
- SQL without a result (`DROP`, `SET`) — empty result, not an error;
- background compaction of small parquet files with a manifest and manual launch
  (`Flight action compact`);
- overwrite and data deletion (`mode="overwrite"`, `DROP TABLE/VIEW`);
- load privileges (`INSERT`/`CREATE`) and delete (`DELETE`), grants on
  schema and database;
- catalog views (`CREATE VIEW`, inline substitution, `kind=view` in `pg_catalog`);
- password in Flight-login, mandatory session for `do_put`/`compact`;
- session monitoring: `mdp.sessions` / `mdp.session_metrics` (start,
  current query, process I/O);
- session count limit and conditional resource sharing: shares, `os` mode, requesting
  resources with a command with the `CONNECT` privilege (`health.resources`,
  `mdp.resources`).

Remaining from phase 3: structured logs, view columns in `information_schema`,
grants on views, restriction of allowed paths.

**Phase 4 — DML and observability (done).**

- permanent `INSERT`/`UPDATE`/`DELETE` queue with `WAIT`;
- binary v2 WAL with optional group fsync;
- per-table workers with a global parallelism cap;
- `TRUNCATE`, `DETACH`, `ALTER TABLE/VIEW ... SET SCHEMA`;
- DuckDB query progress in `mdp.active_queries`;
- compaction deferral while DML is pending.

**Phase 5 — distribution (next).**

- Flight as a protocol between nodes (exchange of catalog snapshots and data);
- several execution nodes, session routing;
- replication/cache of the catalog;
- after the 1.0 contract, two possible forks are open: a time-series/metrics
  specialization, or the distant agent-native vision codenamed **ansodp**:
  specialized agents (storage optimization, distributed query execution) manage
  MDTPDB nodes through a convenient Flight API.

---

## 15. Open questions

1. **Privileges.** Granularity: object/column? What does `GRANT ALL` mean? How to
   store role inheritance (currently only flat `RoleUser`)?
2. **Temporary tables.** Should they be visible in the session's `pg_catalog` (yes) and
   how to distinguish them from permanent ones during rewriting: a catalog check +
   a list of temporary ones in the session?
3. **Writing.** Permanent DML now exists through the queue (section 6.4).
   Remaining questions: isolation/transaction semantics, backpressure tuning and
   group-fsync defaults.
4. **Transactions.** Currently `BEGIN/COMMIT` are dummies. Are real
   transactions needed in a session (DuckDB supports them) and what is considered atomic when
   writing parquet?
5. **Flight authentication.** Password via `do_action("login", body=JSON)`?
   Shared users with PG?
6. **Session lifecycle.** TTL, limit of concurrent sessions, process
   pool.
7. **Data loading.** `do_put` format: one file = one table? Who
   creates the catalog record — the client or the server?
8. **Catalog.** Does it remain a local DuckDB or is it moved to a separate service?
   Is metadata versioning needed?
9. **pg_catalog.** Enable riffq emulation (simple) or serve the catalog
   through DuckDB's eyes?
10. **Multi-node mode.** Who owns the catalog, how sessions are distributed.

---

## 16. Security review

Date: 2026-12-17 · Version: 0.4.1 + current `main` changes.

This is a focused review of the network-facing surface: PostgreSQL wire,
Arrow Flight, the metrics endpoint, authentication, catalog checks and the
default deployment. It is not a formal penetration test.

### Summary

| Severity | Finding |
|---|---|
| **Resolved** | PostgreSQL TLS is now enforced by a built-in TLS-only listener; plaintext startup is rejected. |
| **Resolved** | Flight sessions now require a separate random `session-token` in addition to the session UUID. |
| **High** | With an empty user catalog, authentication is open; Docker Compose also ships `admin` / `secret`. Never expose such an instance. |
| **Medium** | Metrics are loopback-only by default, but the bearer token is optional and TLS is off by default. |
| **Medium** | No login rate limiting or lockout on PG/Flight; passwords can be brute-forced. |
| **Medium** | No per-query statement timeout; a user with query access can occupy a session with a long query. Session sharing limits help, but do not replace timeouts. |
| **Medium** | PG queries are logged at INFO (`pg: query ... sql=...`). Sensitive values in SQL end up in logs. |
| **Low** | The Flight `health` action exposes version, resource limits and counters without a session. |
| **Low** | Container publishes PG/Flight on all interfaces in the examples; a firewall is still required. |

### What is already protected

- Passwords are stored as PBKDF2-SHA256 with 200,000 iterations and a random
  salt; comparison is constant-time (`core/auth.py`).
- SQL rewrite blocks `ATTACH`, `COPY`, `INSTALL`, `LOAD` and direct file
  functions such as `read_parquet`/`read_csv`.
- Catalog grants are checked before queries; `mdp_query` still goes through
  the normal rewrite and permission layer.
- The container runs as the unprivileged `mdtpdb` user.
- Prepared statements use a describe phase without DDL/DML side effects.
- Flight TLS rejects plaintext clients; PG TLS encrypts when the client asks
  for it (see the caveat above).

### Encrypted connections

### PostgreSQL

The server supports TLS through riffq:

```yaml
tls:
  enabled: true
  cert_file: /certs/server.crt
  key_file: /certs/server.key
  ca_file: /certs/ca.crt
```

Environment equivalents: `MDTPDB_TLS_ENABLED`, `MDTPDB_TLS_CERT`,
`MDTPDB_TLS_KEY`, `MDTPDB_TLS_CA`. Paths must be readable by the server
process; in Docker mount them read-only (for example
`-v /etc/mdtpdb/certs:/certs:ro`).

Clients:

```bash
psql "host=db.example.com port=5432 dbname=main user=admin sslmode=verify-full sslrootcert=/certs/ca.crt"
```

`sslmode=require` encrypts but does not verify the server name. Prefer
`verify-full` with a proper CA and a certificate whose SAN matches the host.

The built-in listener is TLS-only. It accepts exactly one clear-text packet,
the 8-byte PostgreSQL `SSLRequest`, answers `S`, terminates TLS and forwards the
decrypted stream to riffq on loopback. A plaintext `StartupMessage` receives
`FATAL: TLS is required` and is closed. `sslmode=disable` is therefore rejected;
`sslmode=require` and `verify-full` work.

This closes the opportunistic-TLS gap without forking riffq. The internal riffq
port is loopback-only.

### Arrow Flight

Flight TLS uses `grpc+tls://` and the same certificate:

```python
from pathlib import Path
from mdtpdb_client import MdtpFlightClient

client = MdtpFlightClient(
    "grpc+tls://db.example.com:8815",
    tls_root_certs=Path("/certs/ca.crt").read_bytes(),
)
```

Plaintext `grpc://` against the TLS listener fails. The internal PG-to-Flight
client uses the same CA automatically.

### Metrics

When `tls.enabled` is true, the metrics endpoint is served over HTTPS with the
same certificate. Add a bearer token as well:

```yaml
metrics:
  enabled: true
  host: 127.0.0.1
  port: 9090
  token: change-me

tls:
  enabled: true
  cert_file: /certs/server.crt
  key_file: /certs/server.key
```

```bash
curl --cacert /certs/ca.crt \
  -H "Authorization: Bearer change-me" \
  https://127.0.0.1:9090/metrics
```

TLS protects the channel; the token protects against other processes on the
same host or a misconfigured reverse proxy. Without a token, loopback/firewall
is the only access control. The token is configured as `metrics.token` or
`MDTPDB_METRICS_TOKEN`.

### Mutual TLS

- Flight supports mutual TLS in pyarrow (`verify_client` + root certificates),
  but MDTPDB does not expose it yet.
- riffq's API used here configures a server certificate/key only; client
  certificate verification is not wired into the PG listener.
- Metrics has no client-certificate requirement.

### Flight session tokens

Login now returns JSON:

```json
{"session_id": "...", "session_token": "..."}
```

Every session operation must send both headers:

```
session-id: <uuid>
session-token: <random secret>
```

The server verifies the token before `get_flight_info`, `do_get`, `do_put`,
`compact`, `cancel` and `logout`. A UUID alone is no longer enough; a request
with a missing or wrong token gets `invalid session token`.

`MdtpFlightClient` handles both values transparently. Older clients that only
send `session-id` must be upgraded; this is an intentional API break. The
session token is not written to logs, while the UUID still appears in
`mdp.sessions` for monitoring.

For defence in depth, keep Flight on a trusted network/mTLS as well; the token
is a bearer credential too, just not one exposed in ordinary logs.

### Complete local example

Generate a test certificate (replace with a real CA in production):

```bash
mkdir -p /etc/mdtpdb/certs
openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
  -keyout /etc/mdtpdb/certs/server.key \
  -out /etc/mdtpdb/certs/server.crt \
  -subj '/CN=mdtpdb' \
  -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1'
chmod 600 /etc/mdtpdb/certs/server.key
```

Run the container with TLS and a metrics token:

```bash
docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 -p 127.0.0.1:9090:9090 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD='change-me' \
  -e MDTPDB_TLS_ENABLED=1 \
  -e MDTPDB_TLS_CERT=/certs/server.crt \
  -e MDTPDB_TLS_KEY=/certs/server.key \
  -e MDTPDB_TLS_CA=/certs/server.crt \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -e MDTPDB_METRICS_TOKEN='change-metrics-token' \
  -v /etc/mdtpdb/certs:/certs:ro \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest
```

The key must be readable by the container UID (`10001`). A read-only mount plus
`chown 10001:10001`/group permissions is preferable to world-readable.

Connect:

```bash
psql "host=127.0.0.1 port=55432 dbname=main user=admin \
      sslmode=verify-full sslrootcert=/etc/mdtpdb/certs/server.crt"

curl --cacert /etc/mdtpdb/certs/server.crt \
  -H "Authorization: Bearer change-metrics-token" \
  https://127.0.0.1:9090/metrics
```

```python
from pathlib import Path
from mdtpdb_client import MdtpFlightClient

client = MdtpFlightClient(
    "grpc+tls://127.0.0.1:8815",
    tls_root_certs=Path("/etc/mdtpdb/certs/server.crt").read_bytes(),
)
client.login(user="admin", password="change-me", database="main")
print(client.query("select 42"))
client.logout()
```

### Deployment checklist

- Set `MDTPDB_USER` and a strong `MDTPDB_PASSWORD`; never leave the catalog
  empty on a reachable network.
- Do not use the Compose `admin`/`secret` pair outside local development.
- Firewall `5432`, `8815` and `9090`; TLS is built into all three listeners.
- Set `metrics.token` and bind metrics to `127.0.0.1`.
- Use `sslmode=verify-full` for PG and `grpc+tls` with a CA for Flight.
- Keep certificates outside the image (read-only mount) and rotate them.
- Reduce query-log verbosity or redact SQL values before production use.
- Add network rate limiting; MDTPDB itself has no login lockout yet.

### Recommended next changes

1. Require the metrics token by default when binding to anything except
   loopback.
2. Add login rate limiting and per-session statement timeouts.
3. Add optional mutual TLS for Flight and metrics.
4. Redact SQL values from INFO logs by default.

## Appendix: terms

| Term | Meaning |
|---|---|
| catalog | metadata database (DuckDB, `metadata_db`) |
| session | a process with a per-session DuckDB file serving the user |
| permanent table | catalog record + parquet folder |
| DML job | validated permanent DML statement tracked by `operation_id` |
| DML WAL | binary v2 durable ingress log, `data/dml.wal` |
| query progress | best-effort DuckDB `query_progress()` percentage for a running query |
| temporary table | a table in the session's DuckDB file (CTAS), outside the catalog; survives suspension |
| snapshot | the authoritative `Metadata` graph held by the metadata service process |
| slot | a shared memory segment (8 MB) for one Arrow batch |
| oid | the global id of an object; `id` is local within a type |
