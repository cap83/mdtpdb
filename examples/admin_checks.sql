-- Administrator checks for MDTPDB 0.0.10+.
-- All mdtpdb.* views below require a superuser.

\pset pager off

-- Is the server alive? Version and counters.
SELECT * FROM mdtpdb.resources;

-- Running queries, heaviest first.
SELECT session_id, user_name, database_name, current_query,
       round(duration_seconds::numeric, 2) AS seconds,
       round(cpu_seconds::numeric, 2) AS cpu,
       memory_bytes, read_bytes, write_bytes
FROM mdtpdb.active_queries
ORDER BY cpu_seconds DESC NULLS LAST;

-- Disk usage by database/table.
SELECT * FROM mdtpdb.database_sizes ORDER BY size_bytes DESC;
SELECT * FROM mdtpdb.table_sizes ORDER BY size_bytes DESC NULLS LAST LIMIT 30;

-- Host CPU, memory, disk and network.
SELECT sampled_at, cpu_percent, memory_used_bytes, memory_total_bytes,
       disk_read_bytes_per_sec, disk_write_bytes_per_sec,
       disk_read_latency_ms, disk_write_latency_ms,
       network_rx_bytes_per_sec, network_tx_bytes_per_sec
FROM mdtpdb.system_metrics;

-- Compaction health.
SELECT * FROM mdtpdb.compaction_status;
SELECT * FROM mdtpdb.compaction_runs ORDER BY started_at DESC LIMIT 20;
SELECT * FROM mdtpdb.compaction_errors ORDER BY occurred_at DESC LIMIT 20;
SELECT database_name, schema_name, table_name, eligible, reason,
       small_file_count, small_bytes, pending_gc_files, pending_gc_bytes
FROM mdtpdb.compaction_tables
ORDER BY small_bytes DESC NULLS LAST;

-- Access control.
SELECT grantee, grantee_type, privilege, object_type, database_name,
       schema_name, object_name, grantable
FROM mdtpdb.privileges
ORDER BY grantee, database_name, object_name;

SELECT * FROM mdtpdb.default_privileges;

-- Backup file manifest (paths relative to the data volume).
SELECT kind, database, schema_name, table_name, size_bytes, file_exists
FROM mdtpdb.backup_manifest
ORDER BY kind, database, table_name;
