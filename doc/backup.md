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
