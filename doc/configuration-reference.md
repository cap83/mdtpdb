# Configuration reference

This document describes every MDTPDB server setting: YAML keys, accepted
values, defaults, operational semantics and environment overrides. The
[administrator guide](admin-guide.md) links to it.

## 1. Configuration loading

### 1.1. File and precedence

1. The config path comes from `--config <path>`. If the flag is absent, the
   `MDTPDB_CONFIG` environment variable is used.
2. If neither is set, the path is `config/server.yaml`.
3. A missing config file is **not fatal**: the server logs a warning and uses
   all defaults. Production deployments should still manage an explicit file.
4. The YAML root must be a mapping; otherwise startup fails. Unknown keys and
   sections are ignored and are not validated as typos.
5. Configuration is read once at startup. Restart the server after changing
   YAML or environment values; there is no hot reload.
6. Relative paths (`metadata_db`, `default_db_path`, `temp_root`, TLS files)
   resolve against the server process's current directory. In the
   official Docker image it is `/app`, so `data/system.db` becomes
   `/app/data/system.db`.

Precedence:

- for ordinary keys: YAML value or built-in default;
- for keys with environment overrides: YAML/default, then the environment
  variable;
- bootstrap variables (`MDTPDB_USER`, `MDTPDB_PASSWORD`, `MDTPDB_DB_NAME`,
  `MDTPDB_DB_PATH`, `MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE`) apply only during
  initialization/creation and do not rewrite existing catalog objects.

### 1.2. Types and validation

| Notation | Meaning |
|---|---|
| `string` | string; paths must be non-empty |
| `int` | integer; ranges are listed below |
| `float` | floating-point number; ranges are listed below |
| `bool` | YAML boolean (`true`/`false`); env uses truthy parsing |
| `port` | integer in `1..65535` |

Wrong types, out-of-range values, missing required TLS files and invalid
`s3.url_style` raise `StartupError` and abort startup. The DML environment
parser has one compatibility exception: invalid numeric env values fall back
to the configured/default value.

### 1.3. Related files

Some paths are derived from `metadata_db`:

- `system.db.wal` (when present): DuckDB catalog WAL;
- `dml.wal`: binary permanent-DML WAL;
- `metadata_service.state.json`: derived metadata-service read-model cache
  (not authoritative and not part of the metadata backup);
- `temp_root`: shared temporary root; `temp_root/sessions` holds per-session
  DuckDB/database spill files and `temp_root/workers` holds spill directories
  for background DML and compaction workers;
- `default_db_path`: data folder of the database created for an empty catalog.

Do not run multiple writers against the same `metadata_db` DuckDB file.

## 2. Top-level settings

| Key | Type | Default | Constraints | Purpose |
|---|---|---|---:|---|
| `metadata_db` | string | `data/system.db` | non-empty string | Path to the authoritative DuckDB catalog (databases, schemas, tables, manifests, grants, roles, schema version). Must be writable. `dml.wal` and the derived `metadata_service.state.json` live beside it. |
| `metadata_template` | string | `config/catalog_template.duckdb` | non-empty string | Empty-catalog template used only when `metadata_db` does not exist yet. The image provides this file. |
| `default_db_name` | string | `main` | non-empty string | Name of the database created on first start with an empty catalog. Overridden by the `MDTPDB_DB_NAME`/`MDTPDB_DB_PATH` pair. |
| `default_db_path` | string | `data/main` | non-empty string | Data directory of the default database. Stored in the catalog as its location; relative to the server working directory. |
| `read_only` | bool | `false` | boolean | Server-wide read-only policy. A replication replica is also read-only even when this flag is false. Persistent DDL/DML, ingestion, compaction, backups and background mutations are rejected; SELECT and temporary tables remain available. |
| `temp_root` | string | `data/tmp` | non-empty string | Root for temporary files: session DuckDB files, session spill and spill directories for background DML/compaction workers. May point to a separate disk; must be writable. The corresponding subdirectories are cleared at server startup. |
| `host` | string | `0.0.0.0` | non-empty string | Bind address for PostgreSQL and Arrow Flight listeners. Metrics has a separate `metrics.host`. |
| `pg_port` | port | `5432` | `1..65535` | PostgreSQL wire port. With TLS enabled, this port requires TLS. |
| `flight_port` | port | `8815` | `1..65535` | Arrow Flight port (queries, ingestion, actions). For backward compatibility, `port` is read when `flight_port` is absent; if both are present, `flight_port` wins. |

## 3. `compaction`

Background compaction merges small parquet files produced by ingestion. Manual
compaction through the Flight `compact` action remains available when
`enabled: false`; run budgets and merge limits also apply to manual runs.

| Key | Type | Default | Constraints | Purpose |
|---|---|---|---:|---|
| `enabled` | bool | `true` | boolean | Start the background compaction worker. `false` disables automatic runs but not the service or manual `compact`. |
| `interval_seconds` | int | `60` | `>=1` | Interval between background runs. |
| `min_file_size_mb` | int | `32` | `>=1` | Files below this size count as small merge candidates. |
| `min_files` | int | `4` | `>=2` | Number of small files in a table/partition required for an automatic merge. Manual `compact(force=True)` bypasses this threshold and merges from two files. |
| `target_file_size_mb` | int | `128` | `>=1` | Desired output parquet size; merge batches are grouped up to this size. |
| `grace_seconds` | int | `300` | `>=0` | Minimum age of old files before deletion after a merge. An active reader lease can retain files longer; compaction never deletes them while leased. |
| `max_run_seconds` | int | `120` | `>=0` | Soft budget for one background or manual run; checked before the next table/batch. `0` means unlimited. |
| `max_batch_seconds` | int | `30` | `>=0` | Hard budget for one merge/COPY; an in-progress merge is interrupted, completed batches stay committed. `0` disables interruption. |
| `merge_memory_mb` | int | `512` | `>=0` | DuckDB `memory_limit` for the separate merge worker. `0` disables this explicit limit (DuckDB default). This is a DuckDB limit, not an OS process limit. |
| `merge_threads` | int | `1` | `>=0` | DuckDB `threads` for the merge worker. `0` disables the explicit setting. |
| `defer_if_dml_pending` | bool | `true` | boolean | Background compaction yields while permanent DML is queued or running (run status `deferred`). Manual `compact` still runs. |

`max_run_seconds` is soft: a merge already in progress is not cut mid-file.
`max_batch_seconds` is a hard timer for one merge. Continuous writes can defer
background compaction indefinitely; inspect `deferred_runs` and
`last_defer_reason` in `mdp.compaction_status`.

## 4. `parquet`

| Key | Type | Default | Constraints | Env | Purpose |
|---|---|---|---:|---|---|
| `compression` | string | `snappy` | `snappy`, `zstd`, `none` | `MDTPDB_PARQUET_COMPRESSION` | Compression for every managed parquet file written by MDTPDB: Flight ingestion, CTAS, DML INSERT/UPDATE/DELETE, partition rewrites, compaction and DuckDB import. `none` writes uncompressed files. A config change affects new writes and rewrites (DML/compaction), not existing files; readers support mixed compression. `snappy` keeps files compressed at a modest CPU cost, `zstd` gives smaller files, and `none` maximizes write throughput or keeps output uncompressed. |

This is **file** compression, not Flight stream compression. Stream
compression is a separate client-side choice:
`MdtpFlightClient.put(..., compression="lz4" | "zstd")`; `None` (the default)
sends Arrow batches uncompressed. The two settings are independent: for
example, files can be `snappy` while the stream uses `zstd`, or the reverse.

## 5. `dml`

Permanent DML (INSERT/UPDATE/DELETE on managed tables), queue and WAL settings.
TEMP-table DML is executed by the session DuckDB and is not affected by these
settings. Every `dml.*` key can be overridden by an `MDTPDB_DML_*` variable.
For DML env variables, unparseable numeric values fall back to the YAML/default
value; booleans use the truthy list (`1`, `true`, `yes`, `on`).

| Key | Type | Default | Constraints | Env override | Purpose |
|---|---|---|---:|---|---|
| `queue_size` | int | `10000` | `>=1` | `MDTPDB_DML_QUEUE_SIZE` | Maximum pending permanent-DML jobs. A new submission waits when the queue is full. |
| `insert_batch_jobs` | int | `64` | `>=1` | `MDTPDB_DML_INSERT_BATCH_JOBS` | Maximum consecutive INSERTs to one table coalesced into one parquet file. |
| `insert_batch_wait_ms` | float | `250` | `>=0` | `MDTPDB_DML_INSERT_BATCH_WAIT_MS` | Window for collecting additional INSERTs for coalescing. |
| `max_parallel_workers` | int | `4` | `>=1` | `MDTPDB_DML_MAX_PARALLEL_WORKERS` | DML worker pool size and maximum number of tables executing concurrently. Jobs for one table remain serialized. |
| `worker_memory_mb` | int | `512` | `>=0` | `MDTPDB_DML_WORKER_MEMORY_MB` | DuckDB `memory_limit` for the DML worker connection. `0` disables the explicit limit. |
| `worker_threads` | int | `4` | `>=0` | `MDTPDB_DML_WORKER_THREADS` | DuckDB `threads` for the DML worker connection. `0` disables the explicit setting. |
| `worker_timeout_seconds` | int | `86400` | `>=0` | `MDTPDB_DML_WORKER_TIMEOUT_SECONDS` | Optional deadline for one DML worker RPC/job. `0` disables it; default is 24 hours. On timeout staging is removed and the manifest is unchanged. |
| `file_prefilter` | bool | `true` | boolean | `MDTPDB_DML_FILE_PREFILTER` | For UPDATE/DELETE, first identify matching parquet files through `read_parquet(..., filename=true)` and rewrite only those. `false` uses a full per-file scan. On prefilter failure the server falls back to the full scan with a warning. |
| `group_fsync` | bool | `false` | boolean | `MDTPDB_DML_GROUP_FSYNC` | Batch fsyncs of WAL records across concurrent enqueues into one durability barrier. |
| `group_fsync_window_ms` | float | `5` | `>=0` | `MDTPDB_DML_GROUP_FSYNC_WINDOW_MS` | Maximum wait for forming a group-fsync batch. |
| `group_fsync_max_records` | int | `256` | `>=1` | `MDTPDB_DML_GROUP_FSYNC_MAX_RECORDS` | Maximum WAL records in one group-fsync batch. |
| `group_fsync_max_bytes` | int | `8388608` | `>=1` | `MDTPDB_DML_GROUP_FSYNC_MAX_BYTES` | Maximum WAL bytes in one group-fsync batch (8 MiB by default). |

Operational notes:

- `WAIT` waits for the specific job and is implemented with short status polls,
  so a long job does not hit the 10-minute control-plane RPC timeout. See the
  [SQL reference](sql-reference.md).
- Bind parameters (`$1`/psycopg `%s`) in permanent DML together with `WAIT` are
  not supported in the current riffq image; use SQL literals or run DML
  without `WAIT` and poll `mdp.dml_queue`.
- `group_fsync` trades some enqueue latency for fewer fsync barriers;
  `max_records`/`max_bytes` bound one group and `window_ms` bounds its delay.

## 6. `ingestion`

| Key | Type | Default | Constraints | Purpose |
|---|---|---|---:|---|
| `worker_processes` | int | `2` | `>=1` | Size of the supervised streaming worker pool used by Arrow Flight ingestion. One upload leases one worker; extra uploads wait for a free worker. Each worker receives `workers.process_memory_mb` as its OS limit. |

`ingestion.worker_processes` is not a session limit and does not replace
`sessions.max_active_operations`; it only sizes the pool of processes that
write Flight payloads.

Batches larger than 1 MiB cross from the Flight gateway to the worker through
shared memory (the worker's segment grows to fit the first large batch and is
reused); small batches use ZMQ. If shared memory is unavailable the server
falls back to ZMQ automatically. A large batch occupies memory in both the
gateway and the worker, so several medium batches are preferable to one huge
batch.

## 7. `workers`

| Key | Type | Default | Constraints | Purpose |
|---|---|---|---:|---|
| `process_memory_mb` | int | `0` | `>=0` | Optional **per-process** OS memory cap for execution workers: DML, ingestion, compaction merge and SQL session workers. On Windows this uses a Job Object; on Linux it uses a leaf cgroup v2 when `cgroup_root` is configured. `0` disables the OS cap. Without a usable cgroup/Job Object there is still a parent-death watchdog, but no memory cap. |
| `cgroup_root` | string | `""` | string; Linux only | Delegated cgroup v2 directory with an available memory controller. Empty disables cgroup mode. On non-Linux or when unavailable, the server falls back to watchdog-only behavior. |
| `cgroup_memory_mb` | int | `0` | `>=0`; Linux only | Aggregate `memory.max` for the shared parent cgroup of all child leaves. `0` disables the aggregate limit. Useful only with `cgroup_root`. |

These are OS limits on worker processes, not DuckDB `memory_limit` values. Use
`dml.worker_memory_mb`, `compaction.merge_memory_mb` and session settings for
DuckDB buffer limits; use `workers.process_memory_mb` for OS-level caps.

## 8. `sessions`

| Key | Type | Default | Constraints | Purpose |
|---|---|---|---:|---|
| `max_sessions` | int | `50` | `>=1` | Maximum concurrent logical sessions. Exceeding it returns SQLSTATE `53300`. A session is created on the first query of a connection; this is not a raw TCP-connection limit. |
| `max_sessions_per_user` | int | `0` | `>=0` | Optional maximum concurrent sessions for one user; `0` disables the per-user limit. Exceeding it returns SQLSTATE `53300`. |
| `max_active_operations` | int | `0` | `>=0` | Shared FIFO limit for heavy operations: interactive queries, DML execution, ingestion streams and compaction merge batches. `0` disables admission; excess operations wait in queue. |
| `memory_per_session_mb` | int | `0` | `>=0` | Explicit DuckDB memory limit per session in MiB. `>0` overrides automatic sizing; `0` means automatic. |
| `threads_per_session` | int | `0` | `>=0` | Explicit DuckDB thread count per session. `>0` overrides automatic sizing; `0` means automatic by physical cores. |
| `idle_timeout_seconds` | int | `900` | `>=0` | Seconds of inactivity before a session's DuckDB process is suspended. `0` means never. The per-session DuckDB file stays on disk and is reopened on the next query. The reaper checks every roughly `clamp(timeout/4, 1, 30)` seconds. |

Automatic threads: up to 4 physical cores — all available; 5–6 — 3; 7–16 — 4;
17–32 — 8; more than 32 — 16. Affinity, cpuset and cgroup CPU quota are
considered; if topology detection fails, `os.cpu_count()` is used.

Automatic memory:

- worker budget = `workers.process_memory_mb` when set, otherwise
  `workers.cgroup_memory_mb` when set, otherwise 80% of physical RAM (20% is
  reserved for the control plane);
- session `memory_limit` = worker budget × threads / usable physical CPUs;
- this is a limit, not a reservation: sessions compete first-come-first-served
  and can overcommit;
- `memory_per_session_mb > 0` and `SET mdp_memory_limit` are explicit user
  limits and override automatic sizing.

Without `workers.process_memory_mb` and without cgroup/Job Object memory limits
the server runs in an **unsafe mode**: DuckDB `memory_limit` is a buffer-manager
limit, not a hard process limit. Overcommit can cause OOM-kill or Allocation
failure. Configure cgroup v2 (Linux) or Job Objects (Windows), or otherwise
bound the workers, for production.

After DuckDB-level OOM the server returns a query error but keeps the session
and worker alive: once memory is released the connection remains usable. This
version has no automatic retry and no soft watchdog. Users can request other
limits with `SET mdp_memory_limit` / `SET mdp_threads` (requires `CONNECT` on a
database or superuser). The current plan and load are visible in
`mdp.resources` and `/health`.

Ingestion workers do not use DuckDB spill: their `.ingest-*.tmp` staging files
stay beside the target parquet so the final rename is atomic on the same
filesystem; `temp_root` does not move them.

## 9. `metrics`

| Key | Type | Default | Constraints | Env | Purpose |
|---|---|---|---:|---|---|
| `enabled` | bool | `true` | boolean | `MDTPDB_METRICS_ENABLED` | Enable the Prometheus `/metrics` and `/healthz` endpoint. |
| `host` | string | `127.0.0.1` | non-empty string | `MDTPDB_METRICS_HOST` | Metrics listener address. Loopback-only by default; use a token/firewall/TLS for remote access. |
| `port` | port | `9090` | `1..65535` | `MDTPDB_METRICS_PORT` | Metrics TCP port. |
| `token` | string | `""` | string | `MDTPDB_METRICS_TOKEN` | Optional bearer token (`Authorization: Bearer ...`). Empty disables token checking; set one when exposing metrics beyond loopback. |

Metrics boolean env values use the truthy list (`1`, `true`, `yes`, `on`).
When `tls.enabled` is true, the same certificate is used for HTTPS metrics.

## 10. `tls`

| Key | Type | Default | Constraints | Env | Purpose |
|---|---|---|---:|---|---|
| `enabled` | bool | `false` | boolean | `MDTPDB_TLS_ENABLED` | Enable TLS for PostgreSQL, Arrow Flight and metrics. PG requires TLS; Flight uses `grpc+tls`. |
| `cert_file` | string | `""` | file, required when enabled | `MDTPDB_TLS_CERT` | PEM server certificate. Must exist when `enabled: true`. |
| `key_file` | string | `""` | file, required when enabled | `MDTPDB_TLS_KEY` | PEM server private key. Must exist when `enabled: true`. |
| `ca_file` | string | `""` | optional file | `MDTPDB_TLS_CA` | Optional CA bundle for the internal PG→Flight client and verification; when empty, `cert_file` is used. If set, the file must exist. |

`MDTPDB_TLS_*` uses truthy parsing for `enabled`; the other variables are path
strings. TLS changes require a restart.

## 11. `s3`

S3 is supported only for **read-only external tables**; managed tables,
ingestion, CTAS and compaction stay local. See [S3 external tables](s3.md).

| Key | Type | Default | Constraints | Env | Purpose |
|---|---|---|---:|---|---|
| `enabled` | bool | `false` | boolean | `MDTPDB_S3_ENABLED` | Load DuckDB httpfs and allow reading `s3://` external tables. |
| `region` | string | `""` | string | `MDTPDB_S3_REGION` | S3 region. Empty allows the default settings/credential chain. |
| `endpoint` | string | `""` | string | `MDTPDB_S3_ENDPOINT` | Alternative endpoint, e.g. MinIO `http://127.0.0.1:9000`. |
| `access_key_id` | string | `""` | string | `MDTPDB_S3_ACCESS_KEY_ID` | Access key; empty uses the standard credential chain/IAM. Prefer IAM/secrets over YAML. |
| `secret_access_key` | string | `""` | string | `MDTPDB_S3_SECRET_ACCESS_KEY` | Secret key for S3 access. |
| `session_token` | string | `""` | string | `MDTPDB_S3_SESSION_TOKEN` | Optional session token for temporary credentials. |
| `url_style` | string | `vhost` | `vhost` or `path` | `MDTPDB_S3_URL_STYLE` | URL style; MinIO usually needs `path`. |
| `use_ssl` | bool | `true` | boolean | `MDTPDB_S3_USE_SSL` | Use HTTPS for S3. Set `false` for an HTTP local MinIO endpoint. |
| `install_extension` | bool | `true` | boolean | `MDTPDB_S3_INSTALL_EXTENSION` | Allow `INSTALL httpfs` when needed; disable for air-gapped/preinstalled environments. |

## 12. `duckdb_extensions`

Optional DuckDB extensions are administrator-controlled. SQL users cannot run
`INSTALL` or `LOAD`; only the names in `enabled` are loaded into every session.
Binaries must match the DuckDB build (2.0.1): preinstall them for air-gapped
deployments or set `install: true` to let server startup fetch them from
DuckDB's official extension repository. Network access is required only for
`INSTALL`; `LOAD` of a preinstalled binary and the `install: false` mode are
fully offline. See [DuckDB extensions](duckdb-extensions.md).

| Key | Type | Default | Constraints | Purpose |
|---|---|---|---:|---|
| `enabled` | list of strings | `[]` | safe identifiers | Allowlist of extension names loaded in every session. Names are lower-cased and de-duplicated. |
| `install` | bool | `false` | boolean | Allow `INSTALL` during catalog-service startup. `false` requires preinstalled binaries. Failed installs are logged; a missing extension still fails `LOAD`. |
| `directory` | string | `""` | path or empty | Shared DuckDB `extension_directory`. Empty uses DuckDB's default. The catalog service creates it when installing; session workers require it to exist. |

Extensions are loaded once in the catalog-service startup validation and then
in each new session worker. A missing or incompatible extension aborts startup
with an explicit error. `INSTALL`/`LOAD` and `SET`/`PRAGMA` changes to
extension-policy settings remain rejected in user SQL.

## 13. `query_log`

Structured SQL query history is written asynchronously by the PostgreSQL
gateway and the coordinator/Flight service. Files are JSON Lines, rotated by UTC
day and size, and pruned by age. `mdp.query_log` exposes the currently retained
files to superusers. When enabled, bounded query profiles are written as
`profile-*.jsonl` in the same directory with the same retention settings; see
[Query log](query-log.md) for fields and examples.

| Key | Type | Default | Constraints | Purpose |
|---|---|---|---:|---|
| `enabled` | bool | `true` | boolean | Enable query log files. Disable to stop writing. |
| `directory` | string | `data/query_log` | non-empty path | Directory with `query-*.jsonl` files. |
| `retention_days` | int | `30` | `>=0` | Delete files older than this; `0` keeps files forever. |
| `max_query_chars` | int | `65536` | `>=1` | Truncate SQL text before storing. |
| `max_file_mb` | int | `64` | `>=1` | Rotate a file before it grows beyond this size. |
| `queue_size` | int | `10000` | `>=1` | Bounded per-process async queue; excess records are dropped and counted. |
| `flush_interval_seconds` | float | `1.0` | `>0` | Background flush interval. |

The log is best-effort: a logging failure must not fail a query. SQL is redacted
with the same password masking as server logs. Query log is not a replacement
for durable audit infrastructure; choose retention and access controls
accordingly.

## 14. `profiling`

Query profiles are separate bounded JSONL files (`profile-*.jsonl`) written
asynchronously. They share DuckDB profiling/resource data and are exposed via
`mdp.query_profiles`, `mdp.query_profile_stages` and
`mdp.query_profile_plan_nodes`. See [Query log](query-log.md) for fields and
examples.

| Key | Type | Default | Constraints | Purpose |
|---|---|---|---:|---|
| `enabled` | bool | `true` | boolean | Enable profile collection and files. |
| `directory` | string | `query_log.directory` | non-empty path | Directory for `profile-*.jsonl`; defaults to the query-log directory when omitted. |
| `retention_days` | int | `7` | `>=0` | Delete profile files older than this; `0` keeps them forever. |
| `max_query_chars` | int | `65536` | `>=1` | Truncate SQL text stored in profiles. |
| `max_file_mb` | int | `64` | `>=1` | Rotate a profile file before it grows beyond this size. |
| `queue_size` | int | `10000` | `>=1` | Bounded per-process async queue; excess records are dropped. |
| `flush_interval_seconds` | float | `1.0` | `>0` | Background flush interval. |
| `sample_rate` | float | `1.0` | `0..1` | Share of profiles written; `0` disables sampled writes. |
| `slow_threshold_ms` | float | `500` | `>=0` | Plan-capture threshold for `plan_mode: slow`. |
| `plan_mode` | string | `slow` | `off`, `slow`, `all` | Retain no DuckDB plan nodes, slow-only plans, or all plans. |

## 15. Environment variables

### 13.1. Core and bootstrap

| Variable | Default | Purpose |
|---|---|---|
| `MDTPDB_CONFIG` | `config/server.yaml` | YAML config path when `--config` is not passed. |
| `MDTPDB_USER` | unset | Name of the bootstrap user created for an empty/suitable catalog. Created only with `MDTPDB_PASSWORD`; an existing user keeps its password but may be promoted to superuser if needed. |
| `MDTPDB_PASSWORD` | unset | Password for a newly created bootstrap user. Ignored for an existing user; change explicitly with `ALTER USER`. |
| `MDTPDB_DB_NAME` | `default_db_name` | Name of an explicitly created/checked database. Must be set together with `MDTPDB_DB_PATH`. |
| `MDTPDB_DB_PATH` | `default_db_path` | Data path of an explicitly created database. Must be set together with `MDTPDB_DB_NAME`; if only one is set, the server warns and falls back to YAML defaults. |
| `MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE` | `false` | For a newly created bootstrap user only: any value except `0/false/no/off` forces a first-login password change. |
| `MDTPDB_JSON_OID` | `1` | `1` returns JSON as OID 114; `0/false/no/off` returns it as text OID 25. Compatibility rollback switch. |
| `MDTPDB_RIFFQ_PASSTHROUGH` | `1` | Send user SQL directly to the host (bypassing DataFusion parser limitations). `0/false/no/off` disables it; an official riffq wheel without the setter logs a warning. |

### 13.2. DML, S3, TLS and metrics

The full variable lists are in the sections above: `MDTPDB_DML_*` (12),
`MDTPDB_S3_*` (9), `MDTPDB_TLS_*` (4), `MDTPDB_METRICS_*` (4), and
`MDTPDB_PARQUET_COMPRESSION` (1). Boolean env
values treat `1`, `true`, `yes`, `on` (case-insensitive) as true and everything
else as false. For DML, unparseable numeric env values fall back to the
YAML/default value, and values below the minimum are raised to the minimum;
neither case aborts startup.

## 16. `replication`

Optional catalog change-log replication. Disabled by default. The primary
serves committed catalog metadata through a token-authenticated Arrow Flight
action on its normal Flight port; table data is expected to be available at the
same paths through a replicated filesystem. See [Replication](replication.md)
for the topology, seeding and promotion procedure.

| Key | Type | Default | Constraints | Purpose |
|---|---|---|---:|---|
| `enabled` | bool | `false` | boolean | Enable the primary replication Flight action or the replica worker. |
| `role` | string | `primary` | `primary`, `replica` | `primary` serves change sets; `replica` pulls and applies them. A replica is always read-only. |
| `cluster_id` | string | `default` | non-empty string | Logical cluster identity checked by replicas. |
| `node_id` | string | hostname | non-empty string | This node's identity, reported by status and identity requests. |
| `primary_url` | string | empty | Flight URI; required for replica | Flight target of the primary, e.g. `grpc://primary:8815` or `grpc+tls://primary:8815`. |
| `token` | string | empty | required when enabled | Shared token for the replication Flight action. Treat it as a secret. |
| `poll_interval_ms` | int | `250` | `>=10` | Replica retry/poll interval. |
| `wait_ms` | int | `5000` | `>=0` | Maximum long-poll wait for new changes. |
| `batch_size` | int | `256` | `>=1` | Maximum number of change sets per request. |
| `verify_files` | bool | `true` | boolean | Before applying a change set, wait until referenced local Parquet files exist. |

## 17. Practical notes

- **Secrets.** Prefer env/secret stores for `s3.secret_access_key`, session
  tokens, `metrics.token`, TLS keys and the bootstrap password. User passwords
  are masked in logs, but config files are not a secret store.
- **Docker.** The official image expects `/app/config/server.yaml`. Mount your
  file there or override via environment. Use `--shm-size=1g` for shared-memory
  result slots.
- **Metrics exposure.** `metrics.host` does not inherit `host`; metrics listens
  on loopback by default. For remote metrics, set `metrics.host`,
  `metrics.token` and TLS/firewall as needed.
- **Restart.** YAML/env/TLS changes require a restart; configuration is not
  reloaded on the fly. SQL-level `SET mdp_*` settings are a separate per-session
  runtime mechanism.
- **Post-change check.** After restart verify `/health`, `mdp.resources`,
  `mdp.compaction_status`, `mdp.dml_wal`, and — for TLS — PostgreSQL/Flight
  connections and metrics over the expected protocol.

Related documents: [Administrator guide](admin-guide.md),
[User guide](user-guide.md), [SQL reference](sql-reference.md),
[Metrics](metrics.md), [S3 external tables](s3.md),
[Data loading](data-loading.md).
