# Administrator guide

This guide is for the person who runs the MDTPDB process, its storage and its
network exposure. It describes the current behaviour; the project is
beta until 1.0, so keep the deployment small and keep backups.

Related documents:

- [Deployment](deployment.md)
- [Security boundaries](arch.md#security-boundaries) — TLS, auth model and known gaps;
- [Backup manifest](backup.md) — exact file list and restore procedure;
- [Metrics](metrics.md) — Prometheus endpoint;
- [Data loading](data-loading.md) — Flight and parquet-folder ingestion;
- [SQL reference](sql-reference.md) — every supported statement.

---

## 1. What you operate

MDTPDB is a single server process with three listeners:

| Listener | Default | Purpose |
|---|---|---|
| PostgreSQL wire | `5432` | SQL clients, catalog DDL, DBeaver/psql |
| Arrow Flight | `8815` | data loading, queries, health, compact, cancel, kill |
| Metrics | `127.0.0.1:9090` | Prometheus `/metrics`, `/healthz` |

The parent process owns the **catalog** (a DuckDB file in `data/system.db`) and
spawns one child DuckDB process per session. Table data lives as parquet
folders:

```
data/
├── system.db                  # catalog
└── <database>/<schema>/<table>/*.parquet
```

The parent does not execute user SQL. It authenticates, enforces limits,
resolves the catalog and proxies to the session process. This is why a session
is a process and why `shm-size` matters in Docker.

---

## 2. Deployment checklist

### Docker

```bash
docker run -d --name mdtpdb \
  --restart unless-stopped \
  --shm-size=1g \
  -p 55432:5432 -p 58815:8815 -p 127.0.0.1:9090:9090 \
  -e MDTPDB_USER=admin \
  -e MDTPDB_PASSWORD='change-me' \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -e MDTPDB_METRICS_TOKEN='change-me-too' \
  -v mdtpdb-data:/app/data \
  -v /srv/mdtpdb/certs:/certs:ro \
  cap83/mdtpdb:latest
```

Checklist:

- [ ] `--shm-size=1g` or more. The default 64 MiB breaks the second session.
- [ ] A named volume for `/app/data`; this is the only persistent state.
- [ ] A strong password. `admin`/`secret` is only for a local sandbox.
- [ ] TLS certificates mounted read-only if the server is reachable off-host.
- [ ] Metrics bound to loopback (or protected by a token/firewall).
- [ ] PostgreSQL and Flight ports firewalled to known clients.
- [ ] Backup procedure tested before loading important data.

### Windows

> Windows installers are signed with a self-signed certificate. Windows
> shows an "Unknown publisher" warning until the public certificate is trusted.
> Verify the published SHA-256 checksums before running.

Use the GitHub release installer (`MDTPDB-AllUsers-Setup-<version>.exe` for a
service, `MDTPDB-Setup-<version>.exe` for the current user), where `<version>` is
the release version. The server data and
config live under the installation's data/config directories; the all-users
installer creates the `MDTPDB` Windows service. Keep the data directory out of
temporary folders and back it up as a directory.

### Configuration

The config is `config/server.yaml`; environment variables override the common
settings. Minimum to review:

```yaml
host: 0.0.0.0
pg_port: 5432
flight_port: 8815

temp_root: data/tmp

sessions:
  max_sessions: 50
  max_sessions_per_user: 0
  max_active_operations: 0
  memory_per_session_mb: 0
  threads_per_session: 0
  idle_timeout_seconds: 900

compaction:
  enabled: true
  interval_seconds: 60
  min_file_size_mb: 32
  min_files: 4
  target_file_size_mb: 128
  grace_seconds: 300
  max_run_seconds: 120
  max_batch_seconds: 30
  merge_memory_mb: 512
  merge_threads: 1
  defer_if_dml_pending: true

parquet:
  compression: snappy

dml:
  queue_size: 10000
  insert_batch_jobs: 64
  insert_batch_wait_ms: 250
  max_parallel_workers: 4
  worker_memory_mb: 512
  worker_threads: 4
  group_fsync: false
  group_fsync_window_ms: 5
  group_fsync_max_records: 256
  group_fsync_max_bytes: 8388608

ingestion:
  worker_processes: 2

workers:
  process_memory_mb: 0
  cgroup_root: ""
  cgroup_memory_mb: 0

metrics:
  enabled: true
  host: 127.0.0.1
  port: 9090
  token: "change-me"
```

For every parameter, its type, default, validation, environment override and
operational caveats, see the separate
[Configuration reference](configuration-reference.md). Changes are read at
startup; restart the server after editing the file or environment.

---

## 3. First start and the administrator account

On an empty catalog, `MDTPDB_USER` / `MDTPDB_PASSWORD` create the first user,
which is always a superuser. They are initialization-only: if the user already
exists, the bootstrap password is ignored and must be changed explicitly with
`ALTER USER`. Create regular users with `CREATE USER`; they have no privileges
until granted explicitly.

PostgreSQL-compatible user management is available over the PG port:

```sql
CREATE USER alice WITH PASSWORD 'initial-password';
CREATE USER alice WITH PASSWORD 'initial-password' SUPERUSER;
DROP USER alice;  -- after REASSIGN OWNED when the user owns objects
```

New users (and a freshly bootstrapped administrator) must replace the initial
password on first login. Until they do, every query except the password change
returns `28000`:

```sql
ALTER USER current_user WITH PASSWORD 'new-password';
```

A superuser may change another user's password:

```sql
ALTER USER alice WITH PASSWORD 'reset-password';
```

The password is hashed with PBKDF2 and SQL logs are redacted. The Flight action
`create_user` and `examples/create_user.py` provide the same operation for
automation. A new user has no grants by default.

### If the only superuser forgot the password

`MDTPDB_USER`/`MDTPDB_PASSWORD` are initialization-only and will not reset an
existing account.

If another superuser can still log in, use that account:

```sql
ALTER USER admin WITH PASSWORD 'new-strong-password';
```

If the forgotten account is the only superuser, stop MDTPDB and reset the
catalog offline. The server must be stopped: DuckDB does not allow a second
writer.

```bash
# 1. Stop the server/container.
docker stop mdtpdb

# 2. Back up the catalog first.
docker run --rm -v mdtpdb-data:/data alpine \
  cp /data/system.db /data/system.db.bak

# 3. Reset the password from the same image; it prompts, so the password is
#    not written to shell history.
docker run --rm -it -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest \
  python tools/reset_password.py --catalog /app/data/system.db --user admin

# 4. Start the server again.
docker start mdtpdb
```

For a source checkout, replace the container command with:

```bash
python tools/reset_password.py --catalog data/system.db --user admin
```

The script asks for the password twice, requires at least 8 characters, updates
only `catalog_user.password_hash`, clears the first-login flag, and never prints
the password. It does not change grants or ownership. Replace `mdtpdb-data`
with the actual volume name if it differs.

Create the first database:

```sql
CREATE DATABASE demo;
```

Then connect to `demo` and verify:

```sql
SELECT mdp_version();
SELECT 42;
```

Create a table over Flight or register a parquet folder; see
[Data loading](data-loading.md).

---

## 4. Storage and databases

- `CREATE DATABASE <name> [LOCATION '<folder>']` — creates the catalog entry and
  folder. Default location is `data/<name>`.
- `CREATE SCHEMA <name>` — schema inside the current database.
- Managed tables are folders of parquet files; the catalog stores the file
  manifest.
- External tables store only a path; data is read in place and is read-only.
- `DROP TABLE` removes the catalog entry; managed files are removed, external
  files are not.

Disk visibility:

```sql
SELECT * FROM mdp.database_sizes ORDER BY size_bytes DESC;
SELECT * FROM mdp.table_sizes ORDER BY size_bytes DESC NULLS LAST;
```

`size_bytes` is the sum of local parquet files; external/S3 sizes may be `NULL`.
These views are superuser-only.

Watch the data volume separately with the host:

```bash
df -h /var/lib/docker/volumes/mdtpdb-data/_data
```

---

## 5. Privileges

Privileges: `SELECT`, `INSERT`, `UPDATE`, `CREATE`, `DELETE`, `CONNECT`, `ALL`.
Objects: table, schema, database. A grant on a database/schema covers nested
objects. The same checks filter the catalog views: DBeaver/psql see only the
tables and columns the connected user is allowed to access.

```sql
GRANT SELECT ON TABLE demo.public.sales TO alice;
GRANT INSERT ON TABLE demo.public.sales TO alice;
GRANT UPDATE ON TABLE demo.public.sales TO alice;
GRANT CREATE ON SCHEMA public TO alice;
GRANT CONNECT ON DATABASE demo TO alice;
```

Inspect:

```sql
SELECT * FROM mdp.privileges ORDER BY grantee, database_name, object_name;
SELECT * FROM mdp.default_privileges;
SELECT * FROM mdp.dml_queue;
```

`mdp.dml_queue` (superuser) shows only **permanent** DML jobs: their
`operation_id`, rows affected and errors. DML on TEMP tables is native DuckDB,
runs synchronously and never appears in this queue or in `dml.wal`. Accepted
permanent jobs are persisted to
`data/dml.wal` before the `queued` response; pending jobs are replayed at
startup. The dispatcher limit is `dml.queue_size` /
`MDTPDB_DML_QUEUE_SIZE` (default 10000); when it is full, new submissions wait.
DML workers are per-table; `dml.max_parallel_workers` /
`MDTPDB_DML_MAX_PARALLEL_WORKERS` caps how many tables execute concurrently
(default 4). Each DML worker gets its own DuckDB connection; `worker_memory_mb`
and `worker_threads` set its `memory_limit` and `threads` (defaults 512 MiB and
4; `0` disables that limit). These are DuckDB limits, not OS process caps.
`dml.worker_timeout_seconds` / `MDTPDB_DML_WORKER_TIMEOUT_SECONDS` is an optional
per-job worker deadline: default 86400 seconds (24 hours); set `0` to disable
it for very large UPDATE/DELETE rewrites. `dml.file_prefilter` /
`MDTPDB_DML_FILE_PREFILTER` (default `true`) first checks which parquet files
match the UPDATE/DELETE predicate via `read_parquet(..., filename = true)` and
then rewrites only those files; set it to `false` to force the full per-file
scan.
`workers.process_memory_mb` (default 0, disabled) sets an optional per-process
OS memory cap for DML, ingestion, compaction merge and SQL session workers. On
Windows it uses Job Objects; on Linux it uses cgroup v2 leaves under
`workers.cgroup_root` (a delegated cgroup v2 directory with the memory
controller available). `workers.cgroup_memory_mb` (Linux, default 0) adds an
aggregate `memory.max` on the shared parent cgroup containing all child leaves.
Without a usable cgroup the parent-death watchdog remains the fallback. The WAL
is binary v2; `dml.group_fsync` /
`MDTPDB_DML_GROUP_FSYNC` batches concurrent fsyncs into one durability barrier
(default false). The group is bounded by `group_fsync_window_ms` (default 5),
`group_fsync_max_records` (256) and `group_fsync_max_bytes` (8 MiB). `WAIT` waits for the job to finish; see the
SQL reference for the asynchronous DML contract. Flight uploads use a supervised
ingestion worker pool sized by `ingestion.worker_processes` (default 2).

Cancel a queued or running permanent DML job by its `operation_id`:

```sql
SELECT * FROM mdp_cancel_dml('<operation_id>');
```

The job owner or a superuser may cancel it. A queued job becomes `cancelled`
immediately; a running job is interrupted cooperatively in its DuckDB DML
worker, keeps `running` until the worker acknowledges the interruption, and
then finishes as `cancelled` with SQLSTATE `57014` and error `canceled by
user`. Cancellation is written to the DML WAL, so the job is not replayed after
a restart. Staged files from an interrupted rewrite are not committed and are
cleaned up by the worker path; the target table remains unchanged.
`mdp_cancel`/`mdp_kill` remain for ordinary sessions, while `mdp_cancel_dml`
targets the permanent DML queue.

### Ownership

Every database, schema, table and view has an owner. The owner has all
privileges on the object, even without a `GRANT`; ownership and grants are
independent.

```sql
ALTER TABLE demo.public.sales OWNER TO alice;
ALTER SCHEMA sales OWNER TO alice;
ALTER DATABASE demo OWNER TO alice;
REASSIGN OWNED BY alice TO bob;
```

- `ALTER ... OWNER`: current owner or superuser; the target must be an existing
  user or role.
- `REASSIGN OWNED`: superuser only; moves database, schema, table and view
  ownership from the old principal to the new one.
- Bootstrap `main` and `public` belong to the bootstrap administrator.
- The owner is exposed as `pg_class.relowner`, `pg_namespace.nspowner` and
  `pg_database.datdba`.

### Roles

MDTPDB supports PostgreSQL-style non-login roles: a role is a named group of
privileges, and users inherit every privilege granted to a role they belong to.
Roles require a superuser to create, drop or assign. A role cannot log in and
cannot be a superuser.

#### SQL

```sql
CREATE ROLE analysts;
CREATE ROLE auditors;

GRANT analysts TO alice;
GRANT auditors TO bob;

GRANT SELECT ON TABLE demo.public.sales TO analysts;
GRANT SELECT ON VIEW demo.public.sales_v TO analysts;

REVOKE SELECT ON TABLE demo.public.sales FROM analysts;
REVOKE analysts FROM alice;

DROP ROLE auditors;
DROP ROLE IF EXISTS analysts;
```

A user can belong to several roles; the effective privileges are the union of
the user's own grants and the grants of all assigned roles.

#### What is inherited

- `SELECT`, `INSERT`, `UPDATE`, `CREATE`, `DELETE` and `CONNECT` grants on
  databases, schemas, tables and views;
- default privileges whose grantee is a role (future objects created by the
  owner);
- role membership immediately after the catalog snapshot is refreshed; new
  sessions always see it.

System views for inspection (superuser only):

```sql
SELECT * FROM mdp.roles;
SELECT * FROM mdp.privileges WHERE grantee_type = 'role';
SELECT * FROM mdp.default_privileges WHERE grantee_type = 'role';
```

#### Restrictions

- roles cannot log in and have no password;
- roles cannot be superusers;
- nested role membership (`GRANT role1 TO role2`) is not supported; roles are
  assigned to users only;
- `SET ROLE` is not supported;
- dropping a role removes its memberships and all of its grants;
- only a superuser can run `CREATE ROLE`, `DROP ROLE`, `GRANT <role> TO`,
  `REVOKE <role> FROM` or grant object privileges to a role.

#### Errors

| SQLSTATE | Meaning |
|---|---|
| `42501` | caller is not a superuser |
| `42710` | role or user with this name already exists |
| `42704` | role or user does not exist |

#### Example: read-only analysts

```sql
CREATE USER alice WITH PASSWORD 'initial1';
-- alice changes her password on first login:
-- ALTER USER current_user WITH PASSWORD 'new-password';

CREATE ROLE analysts;
GRANT analysts TO alice;
GRANT SELECT ON TABLE demo.public.sales TO analysts;

-- alice can now read sales; no direct table grant is needed.
```

The runnable SQL example is in
[`examples/roles.sql`](../examples/roles.sql).

#### End-to-end walkthrough

The following is the shortest complete administrator flow and is covered by
[`tests/integration_sql/test_admin_guide_flow.py`](../tests/integration_sql/test_admin_guide_flow.py).
Passwords must contain at least 8 characters.

```sql
-- As the bootstrap administrator.
CREATE DATABASE demo;
```

Connect to `demo`, then:

```sql
-- Two ordinary tables and one shared table.
CREATE TABLE public.orders AS
SELECT * FROM (VALUES (1, 10.50), (2, 20.00)) AS t(id, amount);

CREATE TABLE public.customers AS
SELECT * FROM (VALUES (1, 'Alice'), (2, 'Bob')) AS t(id, name);

CREATE TABLE public.reports AS
SELECT * FROM (VALUES (1, 30.50)) AS t(id, total);

-- Ordinary users; they have no grants yet.
CREATE USER alice WITH PASSWORD 'initial1';
CREATE USER bob WITH PASSWORD 'initial1';

-- Per-user SELECT grants.
GRANT SELECT ON TABLE public.orders TO alice;
GRANT SELECT ON TABLE public.customers TO bob;

-- A non-login role with a shared grant.
CREATE ROLE analysts;
GRANT analysts TO alice;
GRANT analysts TO bob;
GRANT SELECT ON TABLE public.reports TO analysts;
```

Each new user changes their own password on first login:

```sql
ALTER USER current_user WITH PASSWORD 'AlicePass2!';
```

Expected access:

- `alice`: `orders` and `reports`; `customers` returns `42501`;
- `bob`: `customers` and `reports`; `orders` returns `42501`.

To remove the shared access from Alice:

```sql
REVOKE analysts FROM alice;
```

Then a new Alice session can no longer read `reports`.


Default privileges for future objects:

```sql
SELECT mdp_alter_default_privileges(
    'GRANT', 'TABLES', 'SELECT', 'alice', 'admin', 'public');
```

The first argument is `GRANT`/`REVOKE`; see the SQL reference for the full
signature. Superuser bypasses grants. A user with no grants at all is a
transitional open mode — avoid it in shared deployments.

---

## 6. Sessions and resource limits

Each session is a child process; `max_sessions` is a hard cap. Exceeding it
returns `53300`. `max_sessions_per_user` optionally caps how many sessions one
user may hold; `0` disables that per-user limit.

```sql
SELECT * FROM mdp.resources;
SELECT * FROM mdp.sessions;
SELECT * FROM mdp.active_queries ORDER BY cpu_seconds DESC;
```

Useful actions:

```sql
-- cancel one query; the session stays connected
SELECT mdp_cancel('<session_id>');

-- terminate the session and its DuckDB child
KILL '<session_id>';
-- or: SELECT mdp_kill('<session_id>');
```

A regular user may cancel/kill only their own sessions; a superuser may target
any session. The current session cannot be killed (`55000`).

DBeaver/JDBC uses PostgreSQL `CancelRequest` for its Cancel button. MDTPDB
handles it in both plaintext and TLS modes: the running query is cancelled and
the session stays connected.

Per-session resource requests:

```sql
SET mdp_memory_limit = '2GB';
SET mdp_threads = 4;
SET mdp_memory_limit = 'auto';
SET mdp_threads = 0;
```

A `CONNECT` grant or superuser is required. See
[User guide](user-guide.md) for the allocation model.

`sessions.max_active_operations` (default 0, disabled) is a FIFO admission
limit shared by interactive queries, DML execution, ingestion streams and
compaction merge batches. It limits how many heavy operations run concurrently;
queued operations wait instead of starting another one.

### Worker memory limits

`workers.process_memory_mb` and `workers.cgroup_memory_mb` use Linux cgroup v2;
on Windows the per-process limit uses Job Objects. For step-by-step setup,
delegation requirements, systemd and Docker examples, verification and OOM
behavior, see [worker memory limits with cgroup v2](cgroup-administration.md).

Tuning:

- run MDTPDB on a dedicated host/VM with reserved CPU and RAM; cgroup/DuckDB
  limits cannot guarantee resources if unrelated services on the same host
  consume them;
- if the host is shared, constrain the other services with systemd
  slices/cgroups and leave headroom for the kernel, coordinator, compaction and
  page cache;
- keep `max_sessions` below what RAM/`/dev/shm` can support;
- set `max_active_operations` to keep compute-heavy jobs below the CPU/memory
  capacity of the host;
- leave headroom for compaction and the parent;
- automatic memory is a limit, not a reservation; overcommit can cause OOM.
  Without `workers.process_memory_mb` and cgroup/Job Object limits, the server
  runs in an unsafe mode;
- do not raise `threads_per_session` blindly: more DuckDB threads can increase
  memory and CPU contention;
- if antivirus/EDR scans files in real time, exclude the trusted MDTPDB
  installation, data, WAL, session and external-parquet directories (and the
  worker process tree where supported). Do not disable protection globally;
  scanning large parquet files can cause latency, locks and compaction or
  ingestion failures.

---

## 6a. Emergency DML WAL reset

If the DML queue is poisoned or the WAL must be abandoned, a superuser can
reset it explicitly:

```sql
SELECT * FROM mdp_dml_wal_reset('RESET');
```

The operation:

- stops accepting new permanent DML while it runs;
- lets an already running DML job finish;
- cancels queued jobs with `55000`;
- archives the old WAL as `data/dml.wal.reset-<timestamp>-<suffix>`;
- starts a fresh empty WAL.

The literal `'RESET'` is required. The command is not available to normal
users. The archived WAL is kept for inspection; delete it only deliberately.

If the WAL is so corrupt that the server does not start, stop the container and
move `data/dml.wal` aside before starting again. Do not do this while the
server is running.

## 7. Compaction

Small parquet files are merged by a background worker. The default thresholds
are 32 MiB per small file, at least 4 files, target 128 MiB, grace 300 s.
A background/manual run stops before the next table or merge batch after
`max_run_seconds`; one merge is interrupted after `max_batch_seconds`. The
separate merge worker applies `merge_memory_mb` and `merge_threads` to its
DuckDB connection (defaults 512 MiB and 1; `0` disables that limit). Completed
batches are committed, unfinished ones remain for the next run. `0` disables
the corresponding time limit. With `defer_if_dml_pending: true`, background
compaction stops before the next table/batch while permanent DML is queued or
running; the run is reported as `deferred`. A manual compact still runs
explicitly. Continuous writes can therefore postpone background compaction
indefinitely; watch `deferred_runs` and `last_defer_reason` in
`mdp.compaction_status`.

```sql
SELECT * FROM mdp.compaction_status;
SELECT * FROM mdp.compaction_tables ORDER BY small_bytes DESC NULLS LAST;
SELECT * FROM mdp.compaction_runs ORDER BY started_at DESC LIMIT 20;
SELECT * FROM mdp.compaction_errors ORDER BY occurred_at DESC LIMIT 20;
```

Manual run (Flight, superuser):

```python
client.compact(database="demo", table="sales", force=True)
```

or

```bash
python examples/compaction.py --uri grpc://127.0.0.1:8815 \
  --user admin --password secret --database demo --table sales
```

What to watch:

- `eligible=false, reason=below_min_files` — nothing to do yet;
- `pending_gc_files` — old files waiting for `grace_seconds`;
- `compaction_errors` non-empty — a table could not be merged;
- a run with `tables_scanned>0` and `tables_compacted=0` for a long time —
  thresholds may be too high for the load pattern.

`compaction_files` is a per-file diagnostic view and scans the data folders;
do not poll it in a dashboard.

---

## 8. Monitoring

### SQL views

Ready-to-run examples: [`examples/admin_selects.sql`](../examples/admin_selects.sql).

```sql
-- running queries and their resource use
SELECT * FROM mdp.active_queries ORDER BY cpu_seconds DESC;

-- capacity
SELECT * FROM mdp.database_sizes;
SELECT * FROM mdp.table_sizes;

-- host
SELECT * FROM mdp.system_metrics;

-- compaction
SELECT * FROM mdp.compaction_status;
```

`active_queries` uses per-query CPU/I/O counters (query start baseline) and
current RSS. `progress_percent` is DuckDB's progress estimate for the running
query; it is `NULL` when DuckDB cannot estimate it. `cpu_percent` is relative
to one core and can exceed 100.

`waiting_for_client` becomes true when the session worker is blocked because
the client is not consuming result batches; `waiting_for_client_seconds`
reports the wait duration. A long wait with unchanged progress identifies a
suspended portal/result stream:

```sql
SELECT session_id, user_name, query, waiting_for_client_seconds
FROM mdp.active_queries
WHERE waiting_for_client
ORDER BY waiting_for_client_seconds DESC;
```

In addition to session SQL, `mdp.active_queries` includes running permanent
DML jobs. Those rows have `client = 'dml-worker'`, populated `operation_id`,
`kind`, `table_name` and `query`, and `session_id = NULL`. Use `mdp.dml_queue`
for queued and completed jobs.
`system_metrics` is sampled on access; `sample_interval_seconds` tells the
interval used for the rates. Disk/network fields are `NULL` where the platform
cannot provide them without extra dependencies (notably Windows).

### Prometheus

```bash
curl -s -H "Authorization: Bearer change-me" \
  http://127.0.0.1:9090/metrics | head
```

Scrape interval 15–30 s. Keep metrics on loopback or behind a firewall; use
HTTPS when TLS is enabled.

### Health

Flight action `health` needs no session and reports version, sessions and
compaction stats:

```python
from mdtpdb_client import MdtpFlightClient
print(MdtpFlightClient("grpc://127.0.0.1:8815").health())
```

---

## 9. Backup and restore

The catalog is a live DuckDB file; do not copy it with a plain `cp` while the
server is writing. The supported file list is:

```sql
SELECT * FROM mdp.backup_manifest;
```

Recommended procedure:

1. Stop the server (or snapshot the whole data volume).
2. Copy the catalog and all `managed_file` paths from the manifest.
3. Copy external table folders separately if they are local; S3 stays in S3.
4. Start the server and verify a few tables.

For Docker:

```bash
docker stop mdtpdb
docker run --rm \
  -v mdtpdb-data:/data:ro \
  -v /backup/mdtpdb:/backup \
  alpine sh -c 'cp -a /data/. /backup/'
docker start mdtpdb
```

Restore to the **same paths** and the same DuckDB version, remove the old
`data/metadata_service.state.json` and (when not restored) `dml.wal`, and verify
both regular and partitioned tables. Backup RPO is the interval between
successful backups; RTO is measured by the restore drill. Session temporary
databases (`temp_root/sessions`) and TLS keys are not in the manifest. Full details:
[Backup manifest](backup.md).

---

## 10. TLS and network exposure

### PostgreSQL

The built-in listener is **TLS-only**: a plaintext client receives
`FATAL: TLS is required`. Configure:

```yaml
tls:
  enabled: true
  cert_file: /certs/server.crt
  key_file: /certs/server.key
  ca_file: /certs/ca.crt
```

Client:

```bash
psql "host=db.example.com port=55432 dbname=demo user=admin \
      sslmode=verify-full sslrootcert=/certs/ca.crt"
```

### Flight

Use `grpc+tls://` and the CA:

```python
from pathlib import Path
client = MdtpFlightClient(
    "grpc+tls://db.example.com:58815",
    tls_root_certs=Path("/certs/ca.crt").read_bytes(),
)
```

Plain `grpc://` against a TLS listener fails. Flight login requires a session
token; do not expose the Flight port without TLS to untrusted networks.

### Metrics

With TLS enabled, metrics use HTTPS with the same certificate. Set a bearer
token and keep the port loopback-only:

```yaml
metrics:
  host: 127.0.0.1
  token: "change-me"
```

### Practical firewall

Only expose:

- PG port to application subnets;
- Flight port to ingestion subnets;
- metrics to the monitoring host (or scrape through a local agent).

Do not publish `admin`/`secret`, and do not run with an empty user catalog in a
shared network.

---

## 11. Upgrades and rollback

### Docker

```bash
# 1. Back up the volume first (section 9)
docker pull cap83/mdtpdb:latest
docker stop mdtpdb
docker rename mdtpdb mdtpdb-old
docker run -d --name mdtpdb ... cap83/mdtpdb:latest
# verify
docker logs --tail 50 mdtpdb
```

If the new version fails, stop and start `mdtpdb-old` with the same volume. Do
not run two containers against the same volume; DuckDB takes a file lock and
the second server exits with `Conflicting lock is held`.

### Windows

Install the new version over the old one; the installer preserves the data
directory. Verify the service and `SELECT mdp_version()`; keep the previous
installer for rollback.

### Compatibility

The catalog schema can change between releases. Keep a backup and read the
release notes before a major upgrade. Rolling back after a catalog schema
change may require the old binary plus the old catalog file.

---

## 12. Troubleshooting

| Symptom | Check | Action |
|---|---|---|
| `53300: too many sessions` | `mdp.resources`, active sessions | close idle sessions, raise `max_sessions` if RAM allows |
| second session crashes in Docker | `--shm-size` | set at least 1 GiB |
| `Conflicting lock is held` | another server using the same volume | stop the other container/process |
| `42501` on a table | `mdp.privileges` | grant `SELECT`/`INSERT`/`CREATE` |
| query hangs | `mdp.active_queries` | `mdp_cancel`, then `KILL` if needed |
| `57014` after cancel | normal | query was cancelled; session remains usable |
| disk full | `database_sizes`, `compaction_tables`, host `df` | drop old tables, run compaction, expand volume |
| compaction never runs | `compaction_status`, `compaction_errors` | check `enabled`, thresholds, table `reason` |
| external table missing files | folder path / permissions | path must be visible to server uid 10001 |
| Flight connection fails | URI scheme, TLS, port | `grpc+tls://` with CA for TLS servers |
| PG plaintext rejected | TLS-only listener | use `sslmode=require` or `verify-full` |
| data volume not writable | ownership | volume must be writable by uid 10001 |
| high CPU without a query | host/compaction/metrics | inspect `system_metrics` and `compaction_status` |
| service process died | server log `exited unexpectedly; restarting` | coordinator restarts the supervised process; if it keeps failing, inspect the log and restart the server |

Catalog, metadata, gateway and data-worker processes are supervised. A catalog
restart reconnects RPC clients, refreshes the coordinator mirror and reattaches
the DML scheduler; a metadata-service restart reloads its persisted snapshot
from `metadata_service.state.json` beside `system.db`. Do not edit catalog or
state files manually while the server is running.

Useful commands:

```bash
docker logs --tail 200 mdtpdb
docker stats mdtpdb
psql "postgresql://admin:secret@127.0.0.1:55432/demo?sslmode=disable" \
     -f examples/admin_checks.sql
```

---

## 13. Current limitations

- `psql` and JDBC/pgJDBC are mandatory test clients; DBeaver is the only
  tested GUI/SQL UI. Other GUI tools are untested.

- one server process, one catalog file — no horizontal scale-out;
- roles are non-login only; nested role membership and `SET ROLE` are not supported;
- managed S3 ingest is not implemented; S3 is read-only external tables;
- Windows host metrics do not include disk/network rates;
- no per-query statement timeout;
- the project is beta until 1.0; test upgrades and keep backups.

For the full architecture and roadmap, see [Architecture](arch.md).
