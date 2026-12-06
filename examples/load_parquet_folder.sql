-- Register a parquet folder as a read-only external table.
--
-- Run with psql from the directory that contains this file:
--   psql "postgresql://admin:secret@127.0.0.1:55432/main?sslmode=disable" \
--        -v folder=/absolute/path/to/events -f examples/load_parquet_folder.sql
--
-- The path must be visible to the MDTPDB server process, not just to psql.
-- For Docker, copy the folder into a mounted volume, for example
-- /app/data/external/events, and pass that container path.

\set ON_ERROR_STOP on

CREATE DATABASE IF NOT EXISTS parquet_demo;
\connect parquet_demo

DROP TABLE IF EXISTS events_folder;

CREATE EXTERNAL TABLE events_folder
STORED AS PARQUET
LOCATION :'folder';

SELECT count(*) AS rows,
       min(event_time) AS first_event,
       max(event_time) AS last_event
FROM events_folder;

SELECT year, month, count(*) AS rows
FROM events_folder
GROUP BY year, month
ORDER BY year, month;

-- External table size: the folder is read in place, data is not copied.
SELECT database_name, table_name, file_count, size_bytes
FROM mdtpdb.table_sizes
WHERE table_name = 'events_folder';

-- Drop removes only the catalog entry; parquet files stay on disk.
-- DROP TABLE events_folder;
