-- Import the official DuckDB TPC-H sample.
--
-- Place tpch-sf1.db on the server (or mount it read-only):
--   curl -L -o /srv/mdtpdb-imports/tpch-sf1.db \
--     https://blobs.duckdb.org/data/tpch-sf1.db
--
-- Connect as a superuser and run:
SELECT mdtpdb_import_duckdb('/imports/tpch-sf1.db', 'tpch');

-- Reconnect with database=tpch, then:
SHOW SCHEMAS;
SHOW TABLES;
SELECT count(*) FROM customer;
SELECT count(*) FROM lineitem;
