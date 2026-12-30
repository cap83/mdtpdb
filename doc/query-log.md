# Query log

MDTPDB can keep a structured history of SQL statements executed through the
PostgreSQL and Arrow Flight SQL surfaces.

The log is **asynchronous and best-effort**: a logging failure must not fail a
query. It is intended for operational history and bounded auditing, not as a
replacement for an immutable audit system.

## Configuration

```yaml
query_log:
  enabled: true
  directory: data/query_log
  retention_days: 30
  max_query_chars: 65536
  max_file_mb: 64
  queue_size: 10000
  flush_interval_seconds: 1.0
```

| Key | Default | Meaning |
|---|---:|---|
| `enabled` | `true` | Write query-log files. |
| `directory` | `data/query_log` | Directory for `query-*.jsonl` files. |
| `retention_days` | `30` | Delete files older than this; `0` keeps them forever. |
| `max_query_chars` | `65536` | Maximum stored SQL length. |
| `max_file_mb` | `64` | Rotate a file before it grows beyond this size. |
| `queue_size` | `10000` | Per-process bounded queue; overflow is dropped. |
| `flush_interval_seconds` | `1.0` | Background flush interval. |

The default configuration is enabled. Set `query_log.enabled: false` to stop
writing; existing files remain on disk until removed or pruned by a later
enabled run.

## Storage and retention

The PostgreSQL gateway and the coordinator/Flight service each have their own
asynchronous writer. File names start with `query-` and end with `.jsonl`; they
are rotated by UTC date and size. Each line is one JSON object.

Retention is based on file modification time. Both writers prune old files when
started and periodically while running. A long-running deployment therefore
keeps approximately the configured number of days of query files. The log
directory is created with restrictive permissions, and files are opened with
mode `0600`.

The log is a local filesystem facility. It is not part of the catalog database
and is not copied by metadata-only catalog backups.

## Fields

| Field | Meaning |
|---|---|
| `started_at` | UTC timestamp when the statement was received. |
| `host` | Server hostname. |
| `protocol` | `pg` or `flight`. |
| `user_name` | Authenticated user, when available. |
| `database_name` | Selected database, when available. |
| `schema_name` | Selected schema, when available (Flight sessions carry it; PG compatibility queries may leave it empty). |
| `client_ip` | Client IP address from the PostgreSQL connection or Flight peer, when available. |
| `session_id` | Session UUID, when a session was available. |
| `status` | `ok`, `error`, or `canceled`. SQLSTATE `57014` is normalized to `canceled`. |
| `sqlstate` | SQLSTATE error code, if the statement failed. |
| `duration_ms` | Measured control-path duration in milliseconds. |
| `error` | First line of the error text (truncated to 500 characters), if any. |
| `sql` | Statement text, password-redacted and truncated to `max_query_chars`. |

SQL is redacted for `PASSWORD '<value>'` occurrences. Other literals remain in
the log. Treat query-log files as sensitive operational data.

## Reading the log

Superusers can query the currently retained files through the `mdp.query_log`
system view:

```sql
SELECT started_at, protocol, user_name, status, duration_ms, sql
FROM mdp.query_log
ORDER BY started_at DESC
LIMIT 50;

-- recent failures
SELECT started_at, user_name, sqlstate, error, sql
FROM mdp.query_log
WHERE status <> 'ok'
ORDER BY started_at DESC
LIMIT 50;
```

The view reads the retained JSONL files directly. It is superuser-only because
SQL text can contain sensitive values. The view is a snapshot of files present
at query time; it is not a live tail and does not block writers.

## Coverage and limitations

- PostgreSQL statements are logged by the PostgreSQL gateway, including
  statements handled locally (authentication setup, catalog DDL, info functions
  and DML queue submissions).
- Arrow Flight SQL queries and updates are logged by the coordinator/Flight
  service. Internal Flight sessions used by the PostgreSQL gateway are
  suppressed so a PostgreSQL statement is logged once.
- Typed `mdtpdb.flight` ingestion/control calls are not SQL statements and are
  not part of this log.
- Statement duration is the control-path duration available to the protocol
  handler. It is not a per-stage DuckDB profiler and may not include the time a
  client spends consuming a result stream.
- The queue is bounded. If logging cannot keep up, records are dropped rather
  than delaying SQL serving.
- The log does not record bind-parameter values for prepared statements.


## Query profiles

When `query_log.enabled` is true, MDTPDB also writes bounded query-profile
records next to the query log. Profile files use the `profile-*.jsonl` prefix
and the same directory, rotation, retention, queue and password-redaction
settings as the query log. The writer is asynchronous and best-effort; profile
failures never fail SQL.

Profiles are available through four superuser-only system views:

- `mdp.query_profiles` — one summary row per captured statement, including
  `profile_id`, `started_at`, protocol/user/database/schema/session,
  `operation_id` and `target` for DML/CTAS, statement class, query hash,
  duration, rows returned/affected, bytes returned/written and client wait time.
- `mdp.query_profile_stages` — stage timings for each profile: session stages
  `metadata`, `setup`, `execute`, `result_return`; CTAS stages `metadata`,
  `rewrite`, `describe`, `copy`, `fsync`; DML stages `prepare`/`worker`/`commit`
  where applicable.
- `mdp.slow_queries` — the 100 longest retained query-log statements.
- `mdp.recent_errors` — the 100 most recent failed or canceled query-log
  statements.

Example:

```sql
SELECT profile_id, protocol, statement_class, duration_ms,
       rows_returned, rows_affected, bytes_written, sql
FROM mdp.query_profiles
ORDER BY started_at DESC
LIMIT 20;

SELECT stage, duration_ms
FROM mdp.query_profile_stages
WHERE profile_id = 'qp_...'
ORDER BY sequence;
```

The current MVP captures session-executed SELECT/WITH/EXPLAIN/DESCRIBE/SHOW
queries, CTAS exports and permanent DML jobs. PostgreSQL statements handled
locally by the gateway (for example catalog DDL or SET) remain visible in
`mdp.query_log` but do not yet have a query profile. DML queue wait is visible
through `mdp.dml_queue` timestamps and is correlated by `operation_id`; it is
not yet a profile stage. Coalesced INSERT batches write one profile per job
with its own `operation_id`, SQL and `rows_affected`, while the
`prepare`/`worker`/`commit` timings are shared batch timings. Per-operator
DuckDB plans, CPU, peak memory and spill counters are planned for a later
profiling iteration.
