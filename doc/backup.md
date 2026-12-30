# Backup manifest

MDTPDB is an analytical server: source data is normally rebuildable upstream.
Backups are therefore optional and file-level, not a replacement for upstream
pipelines.

The engine exposes the exact file set to copy through:

```sql
SELECT * FROM mdp.backup_manifest;
```

This is a read-only manifest; MDTPDB does not copy anything.

## Manifest rows

| Column | Meaning |
|---|---|
| `kind` | `catalog`, `catalog_wal`, `dml_wal`, `managed_file` or `external_table` |
| `database` | catalog database name |
| `schema_name` | schema name |
| `table_name` | table name |
| `path` | file path or external URI |
| `folder` | parent folder / external prefix |
| `size_bytes` | file size (0 when unknown) |
| `external` | true for external tables |
| `file_exists` | whether a local file exists; `NULL` for a remote URI |
| `snapshot_version` | catalog snapshot used for this manifest |

Typical output:

```
kind           database schema table  path
catalog                                      /app/data/system.db
managed_file   demo     public sales  /app/data/demo/public/sales/part-....parquet
managed_file   demo     public sales  /app/data/demo/public/sales/part-....parquet
external_table demo     public taxi   s3://my-bucket/taxi/
```

The function requires a superuser. For partitioned tables the manifest includes
all files from active partition manifests. It does not include session temporary
databases (`temp_root/sessions`) or configuration/certificate files.

## What to copy

1. `catalog` and, if present, `catalog_wal` and `dml_wal`.
2. All `managed_file` paths, including partition files.
3. `external_table` rows are informational: local external folders may be
   copied separately; S3 remains in S3 and is not copied by MDTPDB.

External tables have no managed file manifest. Copying their folder is the
caller's decision and is not tracked by the catalog.

## Metadata-only backup from a running server

The catalog can be copied to a standalone DuckDB file without stopping the
server. The parent process uses `COPY FROM DATABASE` under the catalog lock, so
no live `.db`/WAL copy is involved.

Connect with `psql` and call the SQL function:

```bash
psql "postgresql://admin:secret@127.0.0.1:5432/main" \
  -c "SELECT * FROM mdp_backup_metadata('/backups/mdtpdb-metadata-2026-12-07.duckdb');"
```

The path is interpreted on the **server** host or container. In Docker, mount a
backup directory into the container and use the published PostgreSQL port:

```bash
docker run ... -v /srv/mdtpdb-backups:/backups cap83/mdtpdb:latest

psql "postgresql://admin:secret@127.0.0.1:55432/main" \
  -c "SELECT * FROM mdp_backup_metadata('/backups/mdtpdb-metadata-2026-12-07.duckdb');"
```

`tools/backup_metadata.py` is an optional Flight-based client for the same
operation; it is not required for the PostgreSQL workflow.

The function is superuser-only when users are configured. It returns one row
with `path`, `size_bytes`, `source_database` and `snapshot_version`. The
resulting file is a normal DuckDB catalog and contains:

- databases, schemas, tables and columns;
- table locations and `files` manifest;
- views and functions;
- users and password hashes;
- roles, role membership and grants;
- default privileges;
- the catalog schema version.

It does **not** contain parquet table data, external S3 objects, TLS
certificates or `config/server.yaml`.

The SQL function returns the server-side path, file size, source database and
snapshot version. If the target exists, it refuses to overwrite it.

> **DuckDB 2.0 note:** a new database file created by DuckDB 2.0 (including a new
> metadata backup target) uses storage version 69 and cannot be opened by DuckDB
> 1.5. Existing catalog files created by DuckDB 1.5 remain readable by 1.5 unless
> they are explicitly converted to the new storage format; restore backups with
> the same MDTPDB/DuckDB version.

## Restore after a full server loss

1. Stop MDTPDB.
2. Restore the managed parquet files from the file backup to the paths recorded
   in the catalog; restore external data/S3 outside MDTPDB.
3. Put the metadata backup at the configured `metadata_db` path
   (`data/system.db` by default).
4. Remove an old `system.db.wal`, if present, so it is not mixed with the
   restored catalog. If `dml.wal` was not restored from backup, remove it too;
   if it was restored, do not mix it with another WAL.
5. Remove `data/metadata_service.state.json`: it is a derived read-model cache
   and must be rebuilt from the restored catalog.
6. Start the same MDTPDB/DuckDB version and verify users, grants and tables,
   including a partitioned table. The restore drill is
   `tests/integration_sql/test_live_topics.py::test_backup_metadata_and_manifest_restore_drill`.

```bash
# while the container is stopped
docker cp /backups/mdtpdb-metadata-2026-12-07.duckdb \
  mdtpdb:/app/data/system.db
docker exec -u root mdtpdb chown 10001:10001 /app/data/system.db
docker start mdtpdb
```

The restored file already contains users and privileges; no extra `GRANT`
statements are required. Keep the same data paths: catalog `location` values are
not rewritten when the file is restored to another path.

If `MDTPDB_USER`/`MDTPDB_PASSWORD` is set in the container environment after a
restore, they are ignored for users already present in the restored catalog.
Change the password explicitly with `ALTER USER` if needed.

**Consistency note.** A metadata snapshot is only a metadata point-in-time. For
a full backup, take the metadata snapshot and the parquet file backup at the
same time, or stop the server and copy the whole data volume. If compaction
removes old files between the two backups, the restored catalog may refer to
files that no longer exist.

## Consistent backup

The catalog is a live DuckDB file, and compaction may delete parquet files
after a grace period. A plain `cp` while the server is writing is not a
consistent backup.

Recommended:

1. Stop the server (or put the volume into a filesystem snapshot).
2. Copy the manifest files from the stopped volume.
3. Start the server and verify a few tables.

Online mode:

1. Read `mdp.backup_manifest` and record `snapshot_version`.
2. Copy files; after copying, read the manifest again.
3. If `snapshot_version` changed, repeat the backup.
4. For the catalog itself use a volume/filesystem snapshot, not a live
   `cp` of the open DuckDB file.

For Docker, manifest paths are container paths (`/app/data/...`). The volume is
usually mounted at `/app/data`; copy through the volume or a temporary
container, not from the host path guessed by Docker.

```bash
docker run --rm \
  -v mdtpdb-data:/data:ro \
  -v /backup/mdtpdb:/backup \
  alpine sh -c 'cp -a /data/. /backup/'
```

## RPO and RTO

For a single node without replication (PITR is not supported):

- **Backup RPO** is the interval between successful backups. A daily schedule is
  the recommended minimum; use shorter intervals for critical data.
- **Acknowledged-write RPO** under process crash is 0 after a successful
  `commit + CHECKPOINT` (plus fsync of the catalog file/directory on POSIX) and
  fsynced parquet. Power-loss durability depends on the filesystem/disk; on
  Windows `CHECKPOINT` runs but there is no explicit fsync of the catalog file
  because DuckDB holds an exclusive handle.
- **RTO** is the time to copy parquet + metadata backup, start the server and
  verify tables. There is no fixed SLA; measure it with a restore drill on the
  target data volume.

### No point-in-time recovery

MDTPDB does not support point-in-time recovery (PITR), and PITR is not planned.
Permanent table changes are stored as parquet files outside a transactional log;
the DML WAL is an operation queue, and PostgreSQL transaction commands are
accepted only for client compatibility. A backup restores the metadata and
managed files to the point at which they were captured, not to an arbitrary
timestamp.

A backup does not replace upstream data. Check consistency after copying:

```sql
SELECT kind, path
FROM mdp.backup_manifest
WHERE kind <> 'external_table' AND file_exists IS DISTINCT FROM true;
```

For an online backup also compare `snapshot_version` before and after copying;
retry if it changed.

## Restore

1. Stop MDTPDB.
2. Restore the catalog file and parquet files to the **same paths** recorded
   in the manifest.
3. Remove the old `data/metadata_service.state.json` and, when `dml.wal` is not
   restored, the old `dml.wal`.
4. Keep the same DuckDB version; catalog files are version-sensitive.
5. Start the server and run `SELECT count(*)` on a few tables, including a
   partitioned table.

S3 external tables do not need restoring into MDTPDB; their catalog rows point
at the existing URI.

### Rollback after a catalog schema upgrade

When a schema 3 catalog is upgraded to schema 4, the server automatically
creates a standalone catalog-only copy (`.schema3-backup-*.bak`). Rolling back
to an older release that uses schema 3 requires a **full pre-upgrade backup**
(catalog, `dml.wal`, parquet); in-place downgrade is not supported. See
[versioning.md](versioning.md) for the complete policy. Delete
`data/metadata_service.state.json` after restoring a catalog backup.

## Full backup: metadata + data snapshot

In addition to the read-only manifest, the server can take a consistent full
backup: metadata backup plus hardlink snapshots of managed folders. To back up
one database, use the SQL command:

```sql
SELECT *
FROM mdp_full_backup('/backups/mdtpdb-metadata.duckdb', 'demo', 86400);
```

`database` is required: the metadata backup keeps only the selected database
(its schemas, tables, columns, partitions, views, functions and related
grants); users/roles remain global. After restore the server contains only that
database. The result contains `metadata_path`, `restore_manifest_path`,
`catalog_version`, `snapshot_count` and `snapshot_ids`.

The server-side API is:

```python
backup = server.begin_backup(
    "/backups/mdtpdb-metadata.duckdb",
    database="demo",
    ttl_seconds=86400,
    user="admin",
)
```

`begin_backup`:

1. pauses DML and waits for active DML jobs;
2. acquires a catalog reader lease;
3. creates the metadata backup and records the exact `snapshot_version`;
4. creates hardlink snapshots of local managed folders;
5. returns the snapshot list and the restore manifest path.

Snapshots cover local database roots and managed table folders outside those
roots. External/S3 tables are not copied. Hidden staging/temp entries
(`.ingest-staging`, `.tmp`, and similar) are skipped.

`begin_backup` does not include `dml.wal` or the DML queue; it captures the
committed state. DML pause waits for active jobs, but ingestion, compaction and
DDL are not stopped. The reader lease prevents deletion or moving of files
referenced by the metadata backup; new files may still appear in a snapshot
folder as extra files.

Every snapshot starts as `active`. After copying, call `finish_snapshot` (which
starts the TTL) and/or `delete_snapshot`.

### Restore manifest and restoring on another server

`begin_backup` writes `<metadata>.restore.json` next to the metadata backup.
It contains the old data roots, snapshot paths and catalog version details.

If the new server uses the **same paths**, put the metadata backup at
`metadata_db` and copy the snapshot folders to the old paths; no metadata edits
are needed.

For a different layout, run the offline script:

```bash
python tools/restore_backup.py \
  --manifest /backup/mdtpdb-metadata.duckdb.restore.json \
  --metadata-backup /backup/mdtpdb-metadata.duckdb \
  --destination /old/data/main=/new/data/main \
  --metadata-out /new/data/system.db
```

`--metadata-backup` is required when the metadata backup was copied to another
location (for example, to another server), because the manifest records the old
absolute path. The script also understands `source_aliases` from the manifest,
so relative paths such as `data/main` are rewritten even when the original
`cwd` is unavailable on the restore machine.

The script:

- copies snapshot folders to the new destinations;
- copies the metadata backup and rewrites `catalog_database.location` and
  `catalog_table.location`;
- never opens the source metadata backup for writing;
- requires a `--destination` mapping for every snapshot source;
- refuses to proceed while catalog move intents are pending.

If snapshot folders were copied elsewhere first, map their local paths with
`--snapshot-from OLD_SNAPSHOT=LOCAL_SNAPSHOT`. If data was copied manually,
use `--no-copy`.

The script does not rewrite `catalog_change_log` or external table locations
outside mapped roots; verify those separately. Stop the target server before
running it.

After restore, start the server with `metadata_db` pointing at `metadata-out`
(or place it at the standard `data/system.db`) and remove the derived
`data/metadata_service.state.json`. Full backup does not copy `dml.wal` or the
DML queue: it captures committed state.

## What is not in the manifest

- `temp_root/sessions` (temporary session databases) and `temp_root/workers`
  (worker spill files);
- `data/metadata_service.state.json` (derived read-model cache; rebuilt from the
  catalog after restore);
- TLS certificates, S3 credentials and `config/server.yaml`;
- external S3 objects;
- compaction temporary files.

Back those up separately if needed.

## Related commands

```sql
-- where is the catalog?
SELECT * FROM mdp.backup_manifest WHERE kind = 'catalog';

-- only managed parquet files
SELECT path, size_bytes
FROM mdp.backup_manifest
WHERE kind = 'managed_file'
ORDER BY path;
```
