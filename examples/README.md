# MDTPDB examples

Runnable examples for loading and operating MDTPDB. They use the standalone
`mdtpdb-client` package, which is installed as a server dependency in this
repository. The pandas examples need the optional extra: from a source checkout
run `pip install -e ".[examples]"`; for an external project install
`pip install "mdtpdb-client[pandas]"`.

## Prerequisites

- a running server (default `grpc://127.0.0.1:8815` for Flight and
  `127.0.0.1:5432` for PostgreSQL);
- an existing database, for example `demo`:

  ```sql
  CREATE DATABASE demo;
  ```

- for the SQL examples: `psql` (the PostgreSQL client);
- for TLS-enabled servers: `--tls-ca /path/to/ca.crt` and a `grpc+tls://` URI.

The default credentials below match the development Docker Compose setup. Do
not use `admin` / `secret` on a public host.

## RoastDuckStore demo database

The self-contained RoastDuckStore demo is a Kimball star schema built from
staging tables: dimensions, monthly partitioned sales/returns/web facts and
analytical views. A monthly ETL script demonstrates stage loading,
deduplication, validation and partition swaps. It is useful for testing
SQLAlchemy/dbt/BI examples and for showing MDTPDB.

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\load_demo.py `
    --reset --with-web-events
```

See [RoastDuckStore README](roastduckstore/README.md) for details and
[README.ru.md](roastduckstore/README.ru.md) for the Russian guide. The
`roastduckstore/scenarios/` scripts load a closed month through the
stage→transform→partition-swap pipeline, print an analytics report and retire
old fact partitions.

## dbt example

[`dbt/`](dbt/README.md) is a minimal dbt project with a view, a table, a seed,
a snapshot, generic tests, incremental models, a `merge`-strategy alias, a
microbatch model and the MDTPDB compatibility macros. It shows how to use the
standard `dbt-postgres` adapter against MDTPDB.
See the [dbt support document](../doc/dbt.md) for the checked surface and
boundaries.

## Airflow example

[`airflow/`](airflow/README.md) contains a DAG and sample CSV for loading into
MDTPDB through Arrow Flight. The DAG uses `MdtpdbFlightLoadOperator` from the
optional [`mdtpdb-airflow`](../packages/mdtpdb-airflow/README.md) package and
does not use PostgreSQL DML for loading.

## Kafka example

[`kafka/`](kafka/README.md) contains a Kafka Connect sink configuration and
schemaful JSON messages for loading into MDTPDB through Arrow Flight. The sink
is provided by [`mdtpdb-kafka-connect`](../packages/mdtpdb-kafka-connect/README.md)
and does not load through PostgreSQL DML.

## Spark example

[`spark/`](spark/README.md) contains a PySpark `DataFrameWriter` example using
the [`mdtpdb-spark`](../packages/mdtpdb-spark/README.md) batch sink. It loads
through Arrow Flight, not PostgreSQL DML.

## Flight loading

| File | What it shows |
|---|---|
| `load_flight.py` | one Arrow table, `append` or `overwrite`, then a query |
| `load_flight_batches.py` | several append batches followed by compaction |
| `query_flight.py` | read-only SQL over Flight and a pandas printout |
| `compaction.py` | explicit compaction run and health output |

```powershell
.\.venv\Scripts\python.exe examples\load_flight.py `
    --uri grpc://127.0.0.1:8815 --user admin --password secret `
    --database demo --rows 100000 --mode overwrite

.\.venv\Scripts\python.exe examples\load_flight_batches.py `
    --uri grpc://127.0.0.1:8815 --user admin --password secret `
    --database demo --batches 8 --rows-per-batch 50000

.\.venv\Scripts\python.exe examples\query_flight.py `
    --uri grpc://127.0.0.1:8815 --user admin --password secret `
    --database demo --sql "select region, count(*) from flight_sales group by region"
```

`put` writes a new `part-*.parquet` file, registers the table on first use, and
returns JSON with `rows`, `file`, `registered` and `mode`. `overwrite` swaps the
manifest atomically; old files are removed by compaction after `grace_seconds`.
`load_flight.py --compression lz4|zstd` compresses uploaded Arrow record
batches on the Flight wire; query results are still sent uncompressed by the
server.

## DuckDB database import

| File | What it shows |
|---|---|
| `import_duckdb.sql` | import the official DuckDB TPC-H database |

Download the sample on the server host and mount it read-only:

```bash
mkdir -p /srv/mdtpdb-imports
curl -L -o /srv/mdtpdb-imports/tpch-sf1.db \
  https://blobs.duckdb.org/data/tpch-sf1.db
docker run ... -v /srv/mdtpdb-imports:/imports:ro ...
```

Then run as a superuser:

```sql
SELECT mdp_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

Reconnect with `database=tpch` and query `customer`, `lineitem`, etc. See
[data-loading.md](../doc/data-loading.md#4-importing-a-duckdb-database) for details.

## Roles

| File | What it shows |
|---|---|
| `roles.sql` | create roles, assign users and grant inherited privileges |

See [admin-guide.md](../doc/admin-guide.md#roles) for behavior and restrictions.

## Parquet folder

1. Generate a small Hive-partitioned folder:

   ```powershell
   .\.venv\Scripts\python.exe examples\generate_parquet_folder.py
   ```

   Output goes to `examples/output/events/` with `year=2026/month=01/` and
   `month=02/` partitions.

2. Make the folder visible to the server. For Docker:

   ```bash
   docker cp examples/output/events mdtpdb:/app/data/external/events
   docker exec -u root mdtpdb chown -R 10001:10001 /app/data/external/events
   ```

   For a source/Windows server, use the generated absolute path directly.

3. Register and query it with `psql`:

   ```bash
   psql "postgresql://admin:secret@127.0.0.1:55432/main?sslmode=disable" \
        -v folder=/app/data/external/events \
        -f examples/load_parquet_folder.sql
   ```

   The SQL creates `parquet_demo`, `events_folder`, and checks row counts,
   partition columns and `mdp.table_sizes`.

The external table is read-only: MDTPDB stores only the path and reads
`**/*.parquet` in place. `DROP TABLE` removes the catalog entry but leaves the
folder untouched. For S3 prefixes see [`doc/s3.md`](../doc/s3.md).

## Create a user

`create_user.py` creates or updates a catalog user through the Flight
`create_user` action. The password is hashed on the server (PBKDF2) and is not
written to SQL or logs.

```powershell
# interactive password prompts
.\.venv\Scripts\python.exe examples\create_user.py --user alice --admin-password secret

# generate a random password (printed once)
.\.venv\Scripts\python.exe examples\create_user.py --user alice --admin-password secret --generate-password

# update an existing user
.\.venv\Scripts\python.exe examples\create_user.py --user alice --admin-password secret --update
```

The PostgreSQL-compatible SQL form is:

```sql
CREATE USER alice WITH PASSWORD 'initial-password';
-- or:
CREATE USER alice WITH PASSWORD 'initial-password' SUPERUSER;
```

A new user must change the initial password on first login. Until then every
query fails with `28000` except the password change itself:

```sql
ALTER USER current_user WITH PASSWORD 'new-password';
```

The SQL examples are in `create_user.sql` and `change_password.sql`. A new user
has no grants by default; grant the required privileges:

```sql
GRANT CONNECT ON DATABASE demo TO alice;
GRANT SELECT ON TABLE demo.public.sales TO alice;
```

## Cross-database queries

| File | What it shows |
|---|---|
| `cross_database.sql` | two databases, three-part names and a cross-database JOIN |

## Views and permissions

| File | What it shows |
|---|---|
| `view_permissions.sql` | view creation, strict view grants and revoking base-table access |

## DuckDB SQL features

| File | What it shows |
|---|---|
| `sql_features.sql` | CTE, windows, `QUALIFY`, semi/anti joins, `UNNEST`, structs and `PIVOT` |

## Administration

`admin_checks.sql` is a superuser runbook for sessions, disk, host metrics,
compaction and ACLs. `admin_selects.sql` contains ready-to-run analytical
SELECTs for the same views:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/demo?sslmode=disable" \
     -f examples/admin_checks.sql

psql "postgresql://admin:secret@127.0.0.1:55432/demo?sslmode=disable" \
     -f examples/admin_selects.sql
```

See [`doc/admin-guide.md`](../doc/admin-guide.md) for the full administrator
guide and [`doc/data-loading.md`](../doc/data-loading.md) for loading strategy.

## Notes

- Flight does not execute catalog DDL. Create databases/schemas over PostgreSQL
  first.
- The Flight scripts import `mdtpdb_client`; the legacy
  `mdtpdb.protocols.flight_client` import remains a compatibility shim.
- Keep batches reasonably large. Many tiny files increase metadata and read
  overhead; compaction merges them, but it is cheaper to avoid them.
- The examples do not enable TLS; add `--tls-ca` for a TLS server.
