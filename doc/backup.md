# Backup manifest

MDTPDB is an analytical server: source data is normally rebuildable upstream.
Backups are therefore optional and file-level, not a replacement for upstream
pipelines.

The engine exposes the exact file set to copy through:

```sql
SELECT * FROM mdtpdb.backup_manifest;
```

This is a read-only manifest; MDTPDB does not copy anything.

## Manifest rows

| Column | Meaning |
|---|---|
| `kind` | `catalog`, `catalog_wal`, `managed_file` or `external_table` |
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

The function requires a superuser. It does not include session temporary
databases (`data/sessions`) or configuration/certificate files.

## What to copy

1. `catalog` and, if present, `catalog_wal`.
2. All `managed_file` paths.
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
  -c "SELECT * FROM mdtpdb_backup_metadata('/backups/mdtpdb-metadata-2026-12-07.duckdb');"
```

The path is interpreted on the **server** host or container. In Docker, mount a
backup directory into the container and use the published PostgreSQL port:

```bash
docker run ... -v /srv/mdtpdb-backups:/backups cap83/mdtpdb:latest

psql "postgresql://admin:secret@127.0.0.1:55432/main" \
  -c "SELECT * FROM mdtpdb_backup_metadata('/backups/mdtpdb-metadata-2026-12-07.duckdb');"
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

### Restore after a full server loss

1. Stop MDTPDB.
2. Restore the managed parquet files from the file backup to the paths recorded
   in the catalog; restore external data/S3 outside MDTPDB.
3. Put the metadata backup at the configured `metadata_db` path
   (`data/system.db` by default).
4. Remove an old `system.db.wal`, if present, so it is not mixed with the
   restored catalog.
5. Start the same MDTPDB/DuckDB version and verify users, grants and tables.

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

If `MDTPDB_USER`/`MDTPDB_PASSWORD` is set in the container environment, the
startup bootstrap can update that user after restore. Unset those variables, or
use the intended credentials and expect a password-change prompt.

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

1. Read `mdtpdb.backup_manifest` and record `snapshot_version`.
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

## Restore

1. Stop MDTPDB.
2. Restore the catalog file and parquet files to the **same paths** recorded
   in the manifest.
3. Keep the same DuckDB version; catalog files are version-sensitive.
4. Start the server and run `SELECT count(*)` on a few tables.

S3 external tables do not need restoring into MDTPDB; their catalog rows point
at the existing URI.

## What is not in the manifest

- `data/sessions` (temporary session databases);
- TLS certificates, S3 credentials and `config/server.yaml`;
- external S3 objects;
- compaction temporary files.

Back those up separately if needed.

## Related commands

```sql
-- where is the catalog?
SELECT * FROM mdtpdb.backup_manifest WHERE kind = 'catalog';

-- only managed parquet files
SELECT path, size_bytes
FROM mdtpdb.backup_manifest
WHERE kind = 'managed_file'
ORDER BY path;
```
