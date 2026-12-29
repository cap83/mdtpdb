# Catalog replication and read-only replicas

MDTPDB can run a simple primary/read-only-replica topology:

- the primary accepts all writes and serves committed catalog change sets;
- one or more replicas pull the change sets through a token-authenticated
  Arrow Flight action on the primary's normal Flight port and apply them in
  order;
- replicas serve read queries from the replicated catalog and data;
- Parquet files are replicated outside MDTPDB through a shared or replicated
  filesystem at the same paths on both nodes;
- failover is a manual `mdp_promote_replica()` operation.

This is asynchronous logical replication of **catalog metadata**, not DuckDB WAL
replication. It is intended as a simple warm-standby/read-replica solution, not
automatic multi-master or quorum-based failover.

## Topology and guarantees

- The primary is the only writable node.
- The replica's `metadata_db` is local to that replica. Do **not** put the
  primary and replica `metadata_db` files on a shared/replicated filesystem.
- Only data roots (Parquet folders) are shared or replicated. They must be
  visible at the same paths on both nodes.
- Replication is asynchronous. The primary does not wait for a replica before
  committing; RPO is the replication lag.
- `dml.wal` and the DML queue are not replicated. Only committed catalog state
  is replicated.
- Both nodes must run the same server/catalog schema version.
- The replica's worker applies only the next expected version. A version gap,
  epoch mismatch or primary version regression stops replication and requires
  re-seeding.
- The replica's `replication.state.json` (next to its local `metadata_db`)
  records role and epoch. It is local state; it is not part of the metadata
  backup.

## Configuration

Primary:

```yaml
read_only: false
replication:
  enabled: true
  role: primary
  cluster_id: production
  node_id: primary-1
  token: "<replication-secret>"
```

Replica:

```yaml
replication:
  enabled: true
  role: replica
  cluster_id: production
  node_id: replica-1
  primary_url: grpc://primary.example:8815
  token: "<replication-secret>"
  poll_interval_ms: 250
  wait_ms: 5000
  batch_size: 256
  verify_files: true
```

`role: replica` forces read-only mode even if `read_only` is false. Replication
uses the normal Flight listener; there is no separate HTTP listener. A dedicated
server can also be started read-only with `read_only: true` and replication
disabled. `primary_url` must be a `grpc://` or `grpc+tls://` Flight URI.

## Initial seed

1. On the primary, create a full metadata snapshot (the data files are expected
   to be available through the replicated filesystem):

   ```sql
   SELECT * FROM mdp_backup_metadata('/shared/replication-seed.duckdb');
   ```

2. Stop the replica if it is running, and copy this metadata snapshot to the
   replica's local `metadata_db` path.
3. Start the replica with the configuration above. It reads the seed version and
   pulls all later change sets.

The seed captures a consistent catalog version under the catalog lock. Do not
copy a `metadata_db` file from a running node by filesystem copy.

## Status

The compact SQL function:

```sql
SELECT * FROM mdp_replication_status();
```

For monitoring, use the superuser-only system view:

```sql
SELECT * FROM mdp.replication_status;
```

The view returns one row for this node:

- `role` — `primary`, `replica`, or `standalone` when replication is disabled;
- `read_only` — effective server policy;
- `cluster_id`, `node_id`;
- `epoch` — primary epoch; a promotion increments it;
- `state` — `primary`, `standalone`, `idle`, `applying`, `retrying`,
  `waiting_files`, `resync_required`, etc.;
- `applied_version` — catalog version applied on this node;
- `primary_version` — last known version reported by the primary;
- `lag_versions` — version difference (0 for a primary; `NULL` until first
  contact on a replica);
- `primary_url` — configured upstream Flight URI on a replica;
- `listen` — primary's Flight endpoint serving the replication action when this
  node is primary;
- `last_apply_at` — last applied replica change-set time (UTC); `NULL` on a
  primary;
- `last_checked_at` — last successful primary identity/change check (UTC);
- `last_change_at` — newest row timestamp in the local catalog change log;
- `last_error` — last replication error.

`mdp.server_info` also reports `mode` (`primary`, `replica`, `standalone`) and
`read_only`; its `capabilities` list includes `catalog_replication`.
`mdp.replication_status` is available to superusers. Timestamps in the view are
UTC.

The replication action is served on the primary's normal Flight port. It is
protected by `replication.token`; the token is a secret. The action exposes
catalog metadata, including users, roles and password hashes, so restrict the
Flight port to the internal network or enable TLS and firewall rules. Replica
connections support `grpc://` and `grpc+tls://` targets; TLS uses the configured
TLS certificate/CA settings.

## Read-only behavior

A read-only server (a replica, or a node with `read_only: true`) allows SELECT,
SHOW, metadata/DESCRIBE commands and temporary tables in a session. It rejects
persistent DDL/DML, permanent INSERT/UPDATE/DELETE, Flight ingestion,
compaction, metadata/full backups and other background mutations with SQLSTATE
`25006` (PostgreSQL) or an equivalent client error.

The global `read_only` policy is also enforced for users with superuser rights.
The replication control commands `mdp_replication_status()` and
`mdp_promote_replica()` remain available where applicable.

A standalone read-only server (`read_only: true` without replication) has no
runtime promote command: change the flag and restart it. The runtime
`mdp_promote_replica()` command is specifically for a replica.

## Promotion

Promotion is manual. The old primary must be stopped or fenced first; MDTPDB
does not use a distributed lease or quorum and cannot prove that another primary
still accepts writes.

1. Stop or fence the old primary.
2. On the replica, inspect `mdp_replication_status()`. Wait for apply to finish
   and check `last_error`.
3. Promote:

   ```sql
   SELECT * FROM mdp_promote_replica();
   ```

   If replication was disconnected/errored, confirm fencing first and run:

   ```sql
   SELECT * FROM mdp_promote_replica(true);
   ```

4. Update client connection strings/DNS to the promoted node.

Promotion stops the replica worker, clears the read-only policy, increments the
epoch and persists the primary role. A restart keeps the promoted node primary.
The old primary must not be restarted in writable mode.

## Limitations and operational notes

- File data is not copied by MDTPDB. A replicated filesystem must make new files
  available before metadata that references them is applied. `verify_files`
  (default true) waits for referenced files.
- If the primary deletes old files while a replica lags, the replica can still
  reference files that are no longer present. Use filesystem snapshots/retention
  or ensure replicas stay close; an acknowledgement-based file-retention protocol
  is future work.
- There is no automatic re-seed. A `resync_required` state means: stop the
  replica, take a new metadata snapshot on the primary, replace the replica
  metadata file, and restart it.
- No synchronous replication mode, automatic failover, multi-writer, or
  per-replica change-log retention is provided.
- Full backup (`mdp_full_backup`) remains a separate operation; it is rejected
  on a read-only node. The metadata-only `mdp_backup_metadata` command can be
  used on the writable primary to create a seed.

## Related documents

- [Backup manifest and full backup](backup.md)
- [Deployment](deployment.md)
- [Configuration reference](configuration-reference.md)
- [High availability runbook](ha.md)
- [Administrator guide](admin-guide.md)
