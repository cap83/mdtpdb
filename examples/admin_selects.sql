-- Administrator SELECT examples for MDTPDB 0.1.0+.
-- Run as a superuser: all mdtpdb.* views are available to superusers.
--
--   psql "postgresql://admin:secret@127.0.0.1:55432/demo?sslmode=require" \
--        -f examples/admin_selects.sql
--
-- Some queries return many rows; LIMIT is intentional.

\pset pager off

-- ===========================================================================
-- 1. What is running now
-- ===========================================================================

-- Top queries by CPU since the current query started.
SELECT
    session_id,
    user_name,
    database_name,
    left(query, 80) AS query_preview,
    round(duration_seconds, 2) AS seconds,
    round(cpu_seconds, 2) AS cpu_seconds,
    round(cpu_percent, 1) AS cpu_percent,
    round(memory_bytes / 1048576.0, 1) AS memory_mb,
    round((read_bytes + write_bytes) / 1048576.0, 1) AS io_mb,
    pid
FROM mdtpdb.active_queries
ORDER BY cpu_seconds DESC NULLS LAST
LIMIT 10;

-- Queries running longer than one minute.
SELECT
    session_id, user_name, database_name,
    left(query, 100) AS query_preview,
    started_at,
    round(duration_seconds, 1) AS seconds,
    round(cpu_seconds, 1) AS cpu_seconds,
    round(memory_bytes / 1048576.0, 1) AS memory_mb
FROM mdtpdb.active_queries
WHERE duration_seconds > 60
ORDER BY duration_seconds DESC;

-- Load by user: how many queries, CPU and memory.
SELECT
    user_name,
    count(*) AS running_queries,
    round(sum(cpu_seconds), 1) AS total_cpu_seconds,
    round(sum(memory_bytes) / 1048576.0, 1) AS total_memory_mb
FROM mdtpdb.active_queries
GROUP BY user_name
ORDER BY total_cpu_seconds DESC NULLS LAST;

-- ===========================================================================
-- 2. Disk usage
-- ===========================================================================

-- Database sizes and their share of all managed data.
SELECT
    database_name,
    size_human,
    table_count,
    file_count,
    round(
        100.0 * size_bytes / nullif(sum(size_bytes) OVER (), 0), 1
    ) AS percent_of_total
FROM mdtpdb.database_sizes
ORDER BY size_bytes DESC;

-- Top 20 tables by size.
SELECT
    database_name, schema_name, table_name,
    size_human, file_count, external
FROM mdtpdb.table_sizes
ORDER BY size_bytes DESC NULLS LAST
LIMIT 20;

-- Largest table in each database.
WITH ranked AS (
    SELECT
        database_name, schema_name, table_name, size_bytes, size_human,
        row_number() OVER (
            PARTITION BY database_name ORDER BY size_bytes DESC NULLS LAST
        ) AS rn
    FROM mdtpdb.table_sizes
)
SELECT database_name, schema_name, table_name, size_human
FROM ranked
WHERE rn = 1
ORDER BY size_bytes DESC NULLS LAST;

-- Tables with many files: a compaction candidate list.
SELECT
    database_name, schema_name, table_name,
    file_count, size_human,
    round(size_bytes / nullif(file_count, 0) / 1048576.0, 1) AS avg_file_mb
FROM mdtpdb.table_sizes
WHERE file_count > 10
ORDER BY file_count DESC
LIMIT 20;

-- External tables (local folder or S3).
SELECT database_name, schema_name, table_name, size_human, location
FROM mdtpdb.table_sizes
WHERE external
ORDER BY database_name, schema_name, table_name;

-- ===========================================================================
-- 3. Host pressure
-- ===========================================================================

SELECT
    sampled_at,
    round(cpu_percent, 1) AS cpu_percent,
    round(memory_used_bytes / 1073741824.0, 1) AS memory_used_gb,
    round(memory_total_bytes / 1073741824.0, 1) AS memory_total_gb,
    round(disk_read_bytes_per_sec / 1048576.0, 1) AS disk_read_mb_s,
    round(disk_write_bytes_per_sec / 1048576.0, 1) AS disk_write_mb_s,
    round(disk_read_latency_ms, 2) AS disk_read_latency_ms,
    round(disk_write_latency_ms, 2) AS disk_write_latency_ms,
    round(network_rx_bytes_per_sec / 1048576.0, 1) AS network_rx_mb_s,
    round(network_tx_bytes_per_sec / 1048576.0, 1) AS network_tx_mb_s,
    active_sessions,
    active_queries
FROM mdtpdb.system_metrics;

-- Session capacity utilization.
SELECT
    max_sessions,
    active_sessions,
    active_queries,
    round(100.0 * active_sessions / nullif(max_sessions, 0), 1) AS session_percent
FROM mdtpdb.resources;

-- ===========================================================================
-- 4. Access control
-- ===========================================================================

-- All grants, readable order.
SELECT
    grantee,
    grantee_type,
    privilege,
    object_type,
    database_name,
    schema_name,
    object_name,
    object_owner,
    grantable
FROM mdtpdb.privileges
ORDER BY grantee, database_name, schema_name, object_name, privilege;

-- Grants per user.
SELECT
    grantee,
    count(*) AS grants,
    count(*) FILTER (WHERE grantable) AS grantable_grants
FROM mdtpdb.privileges
GROUP BY grantee
ORDER BY grants DESC;

-- Who can read a specific table?
SELECT grantee, privilege, grantable
FROM mdtpdb.privileges
WHERE database_name = 'demo'
  AND schema_name = 'public'
  AND object_name = 'sales'
  AND object_type = 'table'
ORDER BY grantee, privilege;

-- Tables without an explicit table-level grant.
-- Schema/database grants may still apply; this is an audit aid, not a
-- complete effective-permission calculator.
SELECT
    ts.database_name, ts.schema_name, ts.table_name, ts.size_human
FROM mdtpdb.table_sizes ts
LEFT JOIN mdtpdb.privileges p
    ON p.database_name = ts.database_name
   AND p.schema_name = ts.schema_name
   AND p.object_name = ts.table_name
   AND p.object_type = 'table'
WHERE p.privilege IS NULL
ORDER BY ts.size_bytes DESC NULLS LAST;

-- Default privileges for future objects.
SELECT
    owner_name, object_type, database_name, schema_name,
    grantee, grantee_type, privilege, grantable
FROM mdtpdb.default_privileges
ORDER BY owner_name, database_name, schema_name, grantee, privilege;

-- ===========================================================================
-- 5. Compaction
-- ===========================================================================

-- Worker state and current work.
SELECT
    enabled, worker_state, running,
    "current_database", "current_schema", "current_table", current_phase,
    current_started_at,
    last_run_started_at, last_run_finished_at, last_run_status,
    last_error,
    runs_total, tables_compacted_total,
    files_removed_total, files_added_total
FROM mdtpdb.compaction_status;

-- Tables that are ready to compact.
SELECT
    database_name, schema_name, table_name,
    eligible, reason,
    file_count, small_file_count,
    round(small_bytes / 1048576.0, 1) AS small_mb,
    pending_gc_files,
    round(pending_gc_bytes / 1048576.0, 1) AS pending_gc_mb
FROM mdtpdb.compaction_tables
WHERE eligible
ORDER BY small_bytes DESC NULLS LAST
LIMIT 20;

-- Recent runs and their efficiency.
SELECT
    run_id, trigger, status,
    started_at,
    round(duration_seconds, 2) AS seconds,
    tables_scanned, tables_compacted,
    files_before, files_after,
    round(bytes_before / 1048576.0, 1) AS before_mb,
    round(bytes_after / 1048576.0, 1) AS after_mb,
    error_count
FROM mdtpdb.compaction_runs
ORDER BY started_at DESC
LIMIT 10;

-- Recent errors.
SELECT
    occurred_at, run_id,
    database_name, schema_name, table_name,
    phase, error_class, error
FROM mdtpdb.compaction_errors
ORDER BY occurred_at DESC
LIMIT 20;

-- Old files waiting for grace_seconds deletion.
SELECT
    database_name, schema_name, table_name, file_name,
    round(size_bytes / 1048576.0, 1) AS size_mb,
    round(age_seconds / 3600.0, 1) AS age_hours,
    eligible_for_delete_at
FROM mdtpdb.compaction_files
WHERE state = 'pending_delete'
ORDER BY eligible_for_delete_at NULLS LAST
LIMIT 50;

-- ===========================================================================
-- 6. Cross-view: heavy query + database size
-- ===========================================================================

SELECT
    a.user_name,
    a.database_name,
    left(a.query, 60) AS query_preview,
    round(a.cpu_seconds, 1) AS cpu_seconds,
    round(a.memory_bytes / 1048576.0, 1) AS memory_mb,
    d.size_human AS database_size
FROM mdtpdb.active_queries a
LEFT JOIN mdtpdb.database_sizes d USING (database_name)
ORDER BY a.cpu_seconds DESC NULLS LAST;
