# Import a DuckDB database

Import a standalone DuckDB file into a new parquet-backed MDTPDB database.
The source file must be readable by the MDTPDB server process.

## SQL

```sql
SELECT mdtpdb_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

`name` is optional; without it the file stem is used. The database name must
start with a letter or underscore and contain only letters, digits and
underscores.

The function returns one row:

```text
database | schemas | tables | rows | views_skipped | location
```

## What is imported

- all base tables from every non-system schema;
- the DuckDB `main` schema becomes the MDTPDB `public` schema;
- each table is written as a parquet file and registered in the catalog;
- views, indexes, constraints and sequences are not copied
  (`views_skipped` reports how many views were skipped).

The target database is created under the data root next to the default
database (`data/<name>` by default). An existing database or target folder is
never overwritten.

## Example with the official DuckDB TPC-H database

Download the pre-generated database on the server host:

```bash
mkdir -p /srv/mdtpdb-imports
curl -L -o /srv/mdtpdb-imports/tpch-sf1.db \
  https://blobs.duckdb.org/data/tpch-sf1.db
```

Mount it read-only into the container (or copy it into the data volume):

```bash
docker run ... -v /srv/mdtpdb-imports:/imports:ro ...
```

Run as a superuser:

```sql
SELECT mdtpdb_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

Then reconnect to database `tpch`:

```sql
SHOW SCHEMAS;
SHOW TABLES;
SELECT count(*) FROM customer;
SELECT count(*) FROM lineitem;
```

The test with `tpch-sf1.db` imports 8 tables and 8,661,245 rows.

## Permissions

The function is available only to superusers. Imported objects are owned by the
importing user and are subject to the normal `GRANT`/`REVOKE` rules. No grants
are created automatically unless default privileges apply.

## Security notes

- The source path is read by the server, not by the client.
- Database, schema and table names are validated before any files are written.
- Import is a one-shot copy; it does not keep the DuckDB file attached and does
  not follow later changes to the source file.
