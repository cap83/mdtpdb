# Loading data

MDTPDB has two data-loading paths:

1. **Arrow Flight `do_put`** — managed ingestion. The server writes parquet
   files into the table folder and updates the catalog.
2. **A parquet folder** — external table. The files stay where they are;
   MDTPDB only registers the path and reads them in place.

Both paths are available alongside normal SQL. Flight is the right choice when
MDTPDB should own the table and its file lifecycle; a folder is the right choice
when parquet is already produced by another system.

> [!IMPORTANT]
> **DML is not the normal bulk-loading path.** For permanent tables, use Arrow
> Flight `do_put`. If you must load through DML, always use batched INSERTs
> (hundreds to thousands of rows per statement). Row-by-row INSERT is only a
> compatibility path and produces many small parquet files.

---

## 1. Before loading

The database must exist. Flight does not execute catalog DDL, so create it over
PostgreSQL once:

```sql
CREATE DATABASE demo;
```

Then connect to `demo` and check permissions. A user needs `CREATE` on the
schema to create a new table, or `INSERT` on an existing table:

```sql
GRANT CREATE ON SCHEMA public TO alice;
GRANT INSERT ON TABLE demo.public.sales TO alice;
```

A superuser has all privileges.

---

## 2. Managed loading over Arrow Flight

### Why Flight

- **Columnar end to end.** Arrow data is sent without converting to CSV or
  JSON. Types such as timestamps, decimals, lists, structs and the extended
  MDTPDB types survive the transfer; see [type compatibility](type-compatibility.md).
- **Server-side parquet.** The client never needs a local DuckDB installation
  or direct access to the data directory. The server writes a parquet part,
  updates the manifest and publishes a catalog snapshot.
- **Atomic modes.** `overwrite` replaces the table contents with a single
  manifest swap; readers see either the old or the new snapshot.
- **Append + compaction.** Incremental loads add files; the compactor merges
  small files without blocking readers (old files remain during
  `grace_seconds`).
- **Same permission layer as SQL.** `CREATE`/`INSERT` checks, session
  authentication and auditing apply to Flight as well.
- **Standard clients.** PyArrow, pandas, Polars and any Arrow Flight
  implementation can talk to the server.

For a new table, Flight `do_put` creates columns from the Arrow schema. For
the extended MDTPDB types (`HUGEINT`, `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`,
`TIMETZ`, `TIMESTAMP_S/MS/NS`, `INTERVAL`, `BIT`, `UNION`, `GEOMETRY`,
`VARIANT`) create the table with SQL `CREATE TABLE` first, then append or
overwrite with Flight. Arrays of these extended types are accepted as Arrow
lists of strings and are exposed as text arrays (`text[]` / `list<string>`);
their native DuckDB type remains in SQL and `mdp_get_ddl`. The minimum
lifecycle is defined in the [type system contract](type-system.md).

Typical Flow:

```
client → Arrow Flight do_put → server writes part-*.parquet
       → catalog manifest update → query sees the table
```

### Python example

The examples use the standalone `mdtpdb-client` package. It is installed in the
server virtual environment; for an external project run
`pip install mdtpdb-client` (or `pip install "mdtpdb-client[pandas]"` when using
`execute()`/`to_pandas()`).

```python
import pyarrow as pa
from mdtpdb_client import MdtpFlightClient

with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
    client.login(user="admin", password="secret", database="demo")

    table = pa.table({
        "sale_id": [1, 2, 3],
        "sold_at": pa.array(
            ["2026-01-01T10:00:00Z", "2026-01-01T10:05:00Z", "2026-01-02T09:00:00Z"],
            pa.timestamp("us", tz="UTC"),
        ),
        "region": ["eu", "us", "eu"],
        "amount": [49.90, 19.90, 199.00],
    })

    result = client.put(
        table,
        "sales",
        database="demo",
        mode="append",       # or "overwrite"
    )
    print(result)
```

The context manager logs out automatically. To compress uploaded Arrow record
batch buffers on the wire, pass `compression="lz4"` or `"zstd"` to `put()`.
Query result batches are currently sent uncompressed by the server. This is
**stream compression** and is independent of `parquet.compression`: the server
setting controls files on disk, while the client compresses the Flight stream.
On a fast LAN or CPU-bound host, `None` may be faster; on a slower link,
`lz4`/`zstd` usually speed up uploads.

Response:

```json
{
  "database": "demo",
  "schema": "public",
  "table": "sales",
  "location": "data/demo/public/sales",
  "file": "part-1d131c7dadcf.parquet",
  "rows": 3,
  "columns": 4,
  "registered": true,
  "mode": "append"
}
```

`registered=true` means the table did not exist and was created during this
load. On later appends it is `false`.

The full runnable version is [`examples/load_flight.py`](../examples/load_flight.py).

### Modes

| Mode | Behaviour | Use it for |
|---|---|---|
| `append` | Adds a new parquet file to the manifest | incremental ingestion, event streams |
| `overwrite` | Writes a new file set and swaps the manifest; old files are removed after `grace_seconds` | full refresh, rebuilding a table |

`overwrite` is atomic from a reader's point of view: a query started before the
swap continues to see the old manifest until it finishes. Old files are kept
for `compaction.grace_seconds` and then removed.

### Batches and compaction

Many small `put` calls create many `part-*.parquet` files. That increases
metadata and read overhead. Prefer fewer, larger batches:

- 50,000–1,000,000 rows per batch is a practical starting point;
- keep the Arrow schema identical across batches;
- after a bulk load, run compaction once:

```python
client.compact(database="demo", table="sales", force=True)
```

The background compactor also handles this automatically; see
[`examples/load_flight_batches.py`](../examples/load_flight_batches.py).

### Performance notes

- **Arrow, not text.** Do not write CSV for ingestion unless the source is CSV;
  build Arrow arrays directly.
- **Compression.** Managed parquet uses `parquet.compression` in
  `server.yaml` (`snappy` by default; `zstd` for smaller files; `none` for
  maximum write speed). The setting applies to all managed writers, while
  existing files keep their format until rewritten. Choose column types
  deliberately (timestamps instead of strings, decimals instead of floats
  where precision matters).
- **Network.** Flight is binary; for remote servers use TLS and test
  `put(compression="lz4")` / `"zstd"`. Stream compression is independent of
  `parquet.compression` and often helps on a slow link; on localhost it may be
  slower because of compression CPU cost.
- **Parent memory.** The Flight gateway and ingestion worker hold one batch at
  a time. A very large single batch needs memory in both the gateway and the
  worker (including the shared-memory segment), so prefer several medium
  batches over one enormous one.
- **Fresh data.** After `put`, a new session/query sees the new snapshot; an
  already-running query keeps its snapshot.

### Errors you may see

| Error | Cause |
|---|---|
| `42501` | no `CREATE`/`INSERT` grant or no active session |
| `42P01` | database/schema/table not found |
| `42P07` | table already exists and the operation is not `overwrite`/append |
| `FlightServerError: do_put: 'table' is required` | missing `table` in the descriptor |
| connection refused | wrong Flight port or TLS URI (`grpc://` vs `grpc+tls://`) |

---

## 3. Loading a parquet folder

A folder of parquet files can be registered as an **external table**. MDTPDB
does not copy the data; it stores the path and queries the folder in place.

This is the right path when another process already produces parquet: Spark,
dbt, a batch exporter, an S3 prefix, or a dataset received from a partner.

### Generate a test folder

```powershell
.\.venv\Scripts\python.exe examples\generate_parquet_folder.py
```

It writes Hive-style partitions:

```
examples/output/events/year=2026/month=01/part-000.parquet
examples/output/events/year=2026/month=02/part-000.parquet
```

### Make the folder visible to the server

The path in `LOCATION` is resolved **by the server process**, not by the psql
client.

- **Docker:** copy the folder into a mounted volume:

  ```bash
  docker cp examples/output/events mdtpdb:/app/data/external/events
  docker exec -u root mdtpdb chown -R 10001:10001 /app/data/external/events
  ```

  Use `/app/data/external/events` in SQL. `docker cp` creates root-owned files;
  the server runs as uid `10001` and must be able to read them.

- **Source/Windows server:** use the absolute folder path, for example
  `C:/data/external/events`.

The `mdtpdb` container user (uid `10001`) must be able to read the files. If
the folder is mounted read-only, that is fine — external tables are read-only.

### Register and query

```sql
CREATE DATABASE IF NOT EXISTS parquet_demo;
-- connect to parquet_demo, then:

CREATE EXTERNAL TABLE events_folder
STORED AS PARQUET
LOCATION '/app/data/external/events';

SELECT count(*), min(event_time), max(event_time)
FROM events_folder;

SELECT year, month, count(*)
FROM events_folder
GROUP BY year, month
ORDER BY year, month;
```

The folder is scanned as `**/*.parquet` with `union_by_name = true`; Hive-style
partition folders become columns such as `year` and `month`.

A complete script is
[`examples/load_parquet_folder.sql`](../examples/load_parquet_folder.sql):

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/main?sslmode=disable" \
     -v folder=/app/data/external/events \
     -f examples/load_parquet_folder.sql
```

### External table properties

- **Read-only.** `INSERT`, `UPDATE`, `DELETE` and `CREATE TABLE ... AS SELECT`
  on an external table are not supported.
- **No manifest.** MDTPDB reads the whole folder. There is no file list to swap,
  so compaction skips external tables.
- **`DROP TABLE` is shallow.** It removes the catalog entry; the parquet files
  remain on disk.
- **Schema is inferred at registration.** Adding columns to the files later may
  require re-registering the table.
- **Permissions.** Reading the table still requires `SELECT`; direct
  `read_parquet` calls are blocked.
- **Size.** `mdp.table_sizes.size_bytes` is `NULL` for external tables whose
  size is unknown (for example S3); local folders are measured.

### Partitioning

MDTPDB has **no managed `PARTITION BY`**. Flight ingest, `CREATE TABLE ... AS
SELECT` and DuckDB import write flat `part-*.parquet` files into one table
folder. The catalog has a `partition_columns` field, but it is reserved and is
not populated by these commands.

Partitioned data is supported through a **read-only external table** with a
Hive-style folder layout:

```text
/app/data/external/events/
  year=2026/
    month=01/part-000.parquet
    month=02/part-000.parquet
```

```sql
CREATE EXTERNAL TABLE events_folder
STORED AS PARQUET
LOCATION '/app/data/external/events';

SELECT year, month, count(*)
FROM events_folder
GROUP BY year, month
ORDER BY year, month;
```

DuckDB infers `year` and `month` from the directory names. Filtering on those
columns enables **partition pruning**: only matching partition files are
opened. Check it with:

```sql
EXPLAIN SELECT *
FROM events_folder
WHERE year = 2026 AND month = '01';
```

The plan should show a file filter and fewer scanned files than the total
number of partitions. Partition types are inferred (`year` is usually
`BIGINT`, `month` is `VARCHAR`), so match the literal type or cast explicitly.

External tables stay read-only: no `INSERT`, compaction, manifest or
`PARTITION BY`; `DROP TABLE` leaves the folder untouched. The same Hive layout
works for S3 prefixes.

### S3 prefixes

S3 works the same way with an `s3://` location:

```sql
CREATE EXTERNAL TABLE events_s3
STORED AS PARQUET
LOCATION 's3://my-bucket/events/';
```

Configuration, credentials and limitations are in [`s3.md`](s3.md).

---

## 4. Importing a DuckDB database

Import a standalone DuckDB file into a new parquet-backed MDTPDB database.
The source file must be readable by the MDTPDB server process.

### SQL

```sql
SELECT mdp_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

`name` is optional; without it the file stem is used. The database name must
start with a letter or underscore and contain only letters, digits and
underscores.

The function returns one row:

```text
database | schemas | tables | rows | views_skipped | location
```

### What is imported

- all base tables from every non-system schema;
- the DuckDB `main` schema becomes the MDTPDB `public` schema;
- each table is written as a parquet file and registered in the catalog;
- views, indexes, constraints and sequences are not copied
  (`views_skipped` reports how many views were skipped).

The target database is created under the data root next to the default
database (`data/<name>` by default). An existing database or target folder is
never overwritten.

### Example with the official DuckDB TPC-H database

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
SELECT mdp_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

Then reconnect to database `tpch`:

```sql
SHOW SCHEMAS;
SHOW TABLES;
SELECT count(*) FROM customer;
SELECT count(*) FROM lineitem;
```

The test with `tpch-sf1.db` imports 8 tables and 8,661,245 rows.

### Permissions

The function is available only to superusers. Imported objects are owned by the
importing user and are subject to the normal `GRANT`/`REVOKE` rules. No grants
are created automatically unless default privileges apply.

### Security notes

- The source path is read by the server, not by the client.
- Database, schema and table names are validated before any files are written.
- Import is a one-shot copy; it does not keep the DuckDB file attached and does
  not follow later changes to the source file.

## 5. Which path should I use?

| | Flight `do_put` | Parquet folder |
|---|---|---|
| Data copied | yes, into the table folder | no, read in place |
| MDTPDB owns files | yes | no |
| Writes | append / overwrite | read-only |
| Compaction | yes | skipped |
| Schema | supplied by the Arrow table | inferred from files |
| Best for | application ingestion, fresh tables | existing lake/export, shared datasets |
| S3 | not implemented for managed ingest | read-only external table |

A common pattern is: land raw parquet in a folder, query it as an external
table, and use `CREATE TABLE ... AS SELECT` to promote a cleaned result into a
managed table (subject to `CREATE` privilege).

---

## 6. Next steps

- [User guide](user-guide.md) — SQL, catalog, permissions, sessions.
- [SQL reference](sql-reference.md) — `CREATE EXTERNAL TABLE`, `GRANT`, `KILL`.
- [S3 external tables](s3.md) — MinIO/AWS setup.
- [Administrator guide](admin-guide.md) — limits, backup, compaction, monitoring.
