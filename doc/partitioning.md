# Partitioning

Partitioning is catalog-managed: the catalog stores the partition specification,
bounds/list values, and a file manifest for every partition. Directory names are
never used to infer the partition key.

The implementation supports RANGE and LIST partitioning, one partition column
per table, explicitly created partitions, and declarative RANGE lifecycle with
automatic partition creation and retention.

## SQL

```sql
CREATE TABLE events (
    event_date DATE,
    id BIGINT
) PARTITION BY RANGE (event_date);

ALTER TABLE events ADD PARTITION p2026_01
    FOR VALUES FROM ('2026-01-01') TO ('2026-02-01');

INSERT INTO events VALUES (DATE '2026-01-10', 1)
    WAIT 5;
```

LIST partitions:

```sql
CREATE TABLE regions (
    region TEXT,
    id BIGINT
) PARTITION BY LIST (region);

ALTER TABLE regions ADD PARTITION p_eu
    FOR VALUES IN ('eu', 'uk');

INSERT INTO regions VALUES ('eu', 1), ('us', 2) WAIT 5;
```

Supported partition operations:

```sql
ALTER TABLE events ADD PARTITION p2026_03
    FOR VALUES FROM ('2026-03-01') TO ('2026-04-01');
ALTER TABLE events DROP PARTITION p2026_03;
ALTER TABLE events DETACH PARTITION p2026_01 TO '<absolute path>';
ALTER TABLE events TRUNCATE PARTITION p2026_01;
TRUNCATE TABLE events;

-- Buffer-backed load: attach a new month or replace an existing one.
ALTER TABLE events ATTACH PARTITION p2026_03
    FOR VALUES FROM ('2026-03-01') TO ('2026-04-01')
    FROM TABLE staging.events_buf;
ALTER TABLE events REPLACE PARTITION p2026_01 FROM TABLE staging.events_buf;
ALTER TABLE events EXCHANGE PARTITION p2026_01 WITH TABLE staging.events_buf;

-- Declarative lifecycle (RANGE, DATE/TIMESTAMP keys):
ALTER TABLE events SET PARTITION INTERVAL '1 month';
ALTER TABLE events SET PARTITION RETENTION '12 months';
```

`ATTACH PARTITION` and `REPLACE PARTITION` read files from an unpartitioned
managed source table in the same database. The source must have exactly the
same column names and types as the target. All source rows are checked against
the target bounds or LIST values before anything is published. `ATTACH`
requires a new partition and explicit `FOR VALUES ...` bounds; `REPLACE`
requires an existing partition. The operation copies the source files into the
partition folder and publishes the new partition manifest in one catalog
commit, so readers never see a partially loaded partition. The source buffer is
not consumed: truncate or overwrite it after a successful swap. Old files of a
replaced partition are retained while active readers may still need them.

`EXCHANGE PARTITION p WITH TABLE source` swaps the data between an existing,
non-empty target partition and an unpartitioned managed source table without
copying parquet bytes. It uses hard links on both sides: the target receives
hard links to the source files, while the source receives hard links to the old
target files. Source and target must be on the same filesystem; otherwise the
command fails instead of silently falling back to a copy. The source table
keeps its identity but now contains the old target partition data, so it can be
truncated or dropped after the exchange. Original files are retained while
active readers may still need their snapshot.

Partition names are simple SQL identifiers. Range is half-open: `[lower, upper)`.
List values are unique across the table. Only the table owner (or a superuser)
can change its partitions.

`SET PARTITION INTERVAL` enables automatic creation of a matching RANGE
partition when INSERT/Flight ingest sees a missing date/timestamp bucket.
`SET PARTITION RETENTION` drops active RANGE partitions whose upper bound is
older than the retention window; expired partitions are pruned after ingest
and during compaction runs. `ALTER TABLE ... PARTITION BY ... INTERVAL` on an
existing table also enables automatic creation for future buckets.

In-flight partition UPDATE/DELETE and compaction acquire per-partition leases.
Retention skips leased partitions; DROP/DETACH/TRUNCATE PARTITION fails while
the target is leased. Leases currently live in process memory with a TTL and
are not part of the catalog.

## Partitioning an existing unpartitioned table

A managed unpartitioned table can be converted in place:

```sql
ALTER TABLE uber.trips
    PARTITION BY RANGE (pickup_datetime) INTERVAL '1 month';
```

The operation accepts DATE or TIMESTAMP keys, and `1 month`, `1 day` or
`1 year` intervals (multiples are accepted, aligned to month/day buckets). It
writes all partition files into a staging directory first, then switches the
catalog in one update; only after that are the old flat files removed. The
operation is blocking and holds the catalog write lock while it runs. Keep an
independent copy of the source data when converting a valuable table.

## Read path and pruning

For a partitioned table the rewriter collects the active partitions, applies
static pruning from the nearest `SELECT`'s `WHERE`, and passes only the selected
partition files to `read_parquet`. If no partition matches, the relation is
replaced with an empty relation that preserves the table schema.

Pruning supports `=`, `<`, `<=`, `>`, `>=`, `BETWEEN`, `IN`, `AND` and `OR`
when the predicate is a direct comparison on the partition key. Any other
expression is treated as unknown and therefore reads all partitions. There is
no dynamic join pruning is implemented.

By default `EXPLAIN` renders a PostgreSQL-style `QUERY PLAN` and appends a
`Partition pruning:` section with the selected partition names and files. With
`is_duckdb_explain = true`, the raw DuckDB output additionally contains an
`explain_key = 'partition_pruning'` row whose `explain_value` is JSON with the
same per-table selection; static pruning is still reflected, including an
explicit empty selection.

`mdp.table_partitions` exposes the catalog state:

```sql
SELECT partition_name, lower_bound, upper_bound, rows, file_count, state
FROM mdp.table_partitions
WHERE table_name = 'events';
```

## Write path

Permanent `INSERT` routes rows with a partition condition derived from the
catalog and writes a staging tree with `COPY ... PARTITION_BY`. The single-job
path reads the INSERT source through a lazy target-typed DuckDB view; coalesced
batches and RANGE auto-creation may first materialize one temporary DuckDB
table. The catalog commit then moves the files into the touched partition
folders. Flight append still splits the incoming Arrow batch by the partition
key and writes one parquet file per touched partition.
Operation ids keep the per-partition files idempotent. A row whose key matches
no partition, or a NULL key, fails the DML operation.

## UPDATE and DELETE

Permanent `UPDATE` and `DELETE` work on partitioned tables. The nearest `WHERE`
on the partition key is used to prune partition candidates before any files are
read; a statement without a partition-key predicate scans all active
partitions. Matching files are rewritten per partition, then all touched
partition manifests are swapped with one catalog commit. `mdp.table_partitions`
reflects the new row and file counts.

Changing the partition key in `UPDATE` is not supported yet: such a statement
fails with SQLSTATE `0A000` because moving a row between partitions is a
separate operation. Updates of non-key columns and all supported `DELETE`
predicates are allowed.

External Hive partitioning and Flight `mode=overwrite` for partitioned tables
are not implemented; use a staging table with `ATTACH`/`REPLACE` for a
manifest-level partition swap. Background and manual compaction merge
small files independently inside each active partition through a per-partition
manifest CAS; old files are removed after the configured grace period.
UPDATE/DELETE also remove obsolete files best-effort after the manifest swap.
Automatic lifecycle applies only to RANGE partitions on DATE/TIMESTAMP keys;
LIST partitions stay explicitly managed. Retention currently has no grace
period for files of dropped partitions.

## Storage layout

```text
<database>/<schema>/<table>/
  partitions/
    p2026_01/
      dml-<operation>-p2026_01.parquet
    p2026_02/
      dml-<operation>-p2026_02.parquet
```

`TableMetadata.partition_columns` is retained for external/Hive metadata and
compatibility; managed partitioning uses `partition_strategy` and
`partition_column`. Partition metadata is stored in `catalog_partition`.

## Compatibility notes

- Existing tables are unpartitioned; no data is moved during upgrade.
- The catalog upsert names every column explicitly, so adding catalog fields
  to an older catalog does not shift values by column position.
- `ALTER TABLE ... SET SCHEMA` moves the whole managed table folder, including
  `partitions/`.
- `DROP TABLE` removes partition catalog rows and the managed folder.
