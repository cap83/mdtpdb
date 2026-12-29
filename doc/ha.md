# High availability runbook

This runbook describes the supported high-availability topology:

- one writable **primary** running MDTPDB;
- one or more **read-only replicas** that apply catalog change sets;
- table data stored on a shared or replicated filesystem with the same path on
  every node;
- **manual failover** using `mdp_promote_replica()`.

This is an asynchronous warm-standby/read-replica setup. It is not automatic
failover, multi-master, or a quorum-based replication system.

The replication protocol itself is described in [Catalog replication and
read-only replicas](replication.md).

## Recommended data layer: MooseFS

MDTPDB has been tested with **MooseFS 4.59.2** in a two-node configuration:

- the primary node runs MooseFS master + chunkserver;
- the replica node runs chunkserver + metalogger;
- data directories use storage goal **2** so every chunk has two copies;
- both MDTPDB nodes mount MooseFS at the same path.

MooseFS is recommended for this topology because it provides replicated chunk
storage, a metalogger for metadata backups, and standard POSIX mounts without
copying files from MDTPDB.

Important MooseFS limitation: the **metadata master is still a single point**.
The metalogger on the second node takes metadata backups, but it is not an
automatic standby master. If the master host is lost, MooseFS must be recovered
manually before MDTPDB can use the filesystem. For full metadata HA, plan a
separate MooseFS master failover design (for example a third host or an
external leader/HA mechanism).

Basic two-node layout:

```text
primary node                         replica node
┌─────────────────────────┐          ┌─────────────────────────┐
│ MooseFS master          │          │ MooseFS chunkserver     │
│ MooseFS chunkserver     │          │ MooseFS metalogger      │
│ MDTPDB primary (RW)     │          │ MDTPDB replica (RO)     │
└─────────────────────────┘          └─────────────────────────┘
             \                              /
              +------ MooseFS mount -------+
                     same path on both
```

For production, use dedicated disks or volumes for MooseFS chunks and monitor
MooseFS capacity, chunk health, and metadata backups.

### MooseFS quick setup

A minimal tested two-node setup:

1. Install MooseFS on both nodes: master + chunkserver on the primary node,
   chunkserver + metalogger on the replica node.
2. Point chunkservers at `MASTER_HOST=<mfs-master>` with `MASTER_PORT=9420`;
   point the metalogger at port `9419`. Add the chunk directories to
   `mfshdd.cfg`.
3. Initialize the master with an empty metadata image, start master and
   chunkservers, then start the metalogger. Enable the services at boot.
4. Mount the same MooseFS path on both MDTPDB nodes and set the data goal to
   `2` (`2CP`).
5. Verify chunk servers, the metalogger, and two valid chunk copies with
   `mfscli` and `mfsfileinfo`.

### Mount MooseFS on both nodes

The exact mount path is a deployment choice. Use the same path on every MDTPDB
node, for example `/mnt/mdtpdb-data`:

```text
<mfs-master>:9421:/ /mnt/mdtpdb-data moosefs _netdev,allow_other,mfsdelayedinit 0 0
```

The `:PORT:/` source form is required. The simple `host:port` form can be
interpreted as a subfolder and produce I/O errors.

Verify the mount and the replication goal:

```bash
findmnt /mnt/mdtpdb-data
mfscli -H <mfs-master> -SIG
mfsfileinfo /mnt/mdtpdb-data/some/table/file.parquet
```

`mfsfileinfo` should show valid copies on both chunkservers.

## MDTPDB filesystem layout

Keep MDTPDB state out of MooseFS:

| Item | Location |
|---|---|
| Table data roots | MooseFS, same path on every node |
| `metadata_db` | Local disk on each node |
| `replication.state.json` | Next to the local `metadata_db` |
| `dml.wal` | Local disk |
| `temp_root`, session databases | Local disk |
| `snapshot_registry` | Local disk |
| `query_log` | Local disk, or disabled |
| Metadata seed/backups | Local disk |

Never put the primary and replica `metadata_db` on a shared filesystem. Never
copy `replication.state.json` from the primary to a replica.

The data root should be the **same absolute path** on every node. If the
catalog stores relative paths such as `data/table`, run MDTPDB from the same
working directory on every node.

## Prepare the primary

Use the primary's normal PostgreSQL and Flight ports. Replication does not need
an extra HTTP port: the replica calls a token-authenticated Flight action on
the primary's normal Flight port.

Example primary configuration:

```yaml
metadata_db: /var/lib/mdtpdb-primary/system.db
default_db_path: /mnt/mdtpdb-data/main
temp_root: /var/lib/mdtpdb-primary/tmp
snapshot_registry: /var/lib/mdtpdb-primary/snapshot_registry
query_log:
  enabled: true
  directory: /var/lib/mdtpdb-primary/query_log

host: 0.0.0.0
pg_port: 5432
flight_port: 8815
read_only: false

replication:
  enabled: true
  role: primary
  cluster_id: production
  node_id: primary-1
  token: "<replication-secret>"
```

The primary must be able to read and write its data roots through the MooseFS
mount. The service should wait for the mount before starting; when using
systemd, add:

```ini
[Unit]
RequiresMountsFor=/mnt/mdtpdb-data
```

For an existing primary, migrate data before enabling replication:

1. Stop the primary and all replicas.
2. Copy the database data roots to MooseFS.
3. Move the metadata DB, state, WAL, temp, query log, and snapshot registry to
   local disks.
4. Mount MooseFS at the common data path and update paths in the configuration.
5. Start the primary and verify `SHOW DATABASES` and a sample query.

Do not put `system.db`, `replication.state.json`, `dml.wal`, temp files, or
query logs on MooseFS.

## Configure the read-only replica

The replica needs:

- a separate local `metadata_db` seeded from the primary;
- the same MooseFS data path;
- its own ports, temp root, snapshot registry, and query-log location;
- `read_only: true` (and/or `role: replica`, which forces read-only);
- the primary's Flight URI and the same replication token.

Example replica configuration:

```yaml
metadata_db: /var/lib/mdtpdb-replica/system.db
default_db_path: /mnt/mdtpdb-data/main
temp_root: /var/lib/mdtpdb-replica/tmp
snapshot_registry: /var/lib/mdtpdb-replica/snapshot_registry
query_log:
  enabled: false

host: 0.0.0.0
pg_port: 5433
flight_port: 8816
read_only: true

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

Use `grpc://` or `grpc+tls://`. With TLS, configure the TLS CA/certificate
settings used by the Flight client. The `replication.token` is a shared secret,
not a user password.

Replication uses the Flight port; there is no separate replication HTTP
listener. Restrict the Flight port to the internal network or protect it with
TLS/firewall rules.

### Initial seed

The replica starts from a consistent metadata snapshot. On the primary:

```sql
SELECT * FROM mdp_backup_metadata('/var/backups/replication-seed.duckdb');
```

Then:

1. Stop the replica.
2. Copy the seed to the replica's local `metadata_db` path.
3. Make sure the same data roots are already visible through MooseFS.
4. Do not copy the primary's `replication.state.json`.
5. Start the replica with `role: replica`.

The seed captures a consistent catalog version under the catalog lock. The
replica worker starts from that version and pulls later change sets.

A replica running in a container must bind-mount the same MooseFS data path and
its local metadata/state directory. The container still must not share the
primary's metadata DB. Use the same MDTPDB server version as the primary.

## Verify the replica

```sql
SELECT * FROM mdp.server_info;
SELECT * FROM mdp.replication_status;
```

Expected replica state:

- `mode=replica`, `read_only=true`;
- `role=replica`;
- `state=idle` when caught up;
- `applied_version` equals `primary_version`;
- `lag_versions=0`;
- `last_apply_at` is populated after a change has been applied.

Compare a sample table on both nodes:

```sql
SELECT count(*) FROM public.events;
```

Verify read-only behavior on the replica:

```sql
INSERT INTO public.events VALUES (...);
```

The replica must reject persistent writes with SQLSTATE `25006`. SELECT and
temporary tables remain available.

Useful MooseFS checks:

```bash
mfscli -H <mfs-master> -SCS
mfscli -H <mfs-master> -SMB
mfsfileinfo /mnt/mdtpdb-data/.../file.parquet
```

The chunkserver list should show both nodes as healthy, and `mfsfileinfo`
should show copies on both chunk servers.

## Manual failover

Failover is deliberately manual:

1. Stop or fence the old primary. MDTPDB does not have a distributed lease or
   quorum and cannot prove that another primary is not still writing.
2. Wait for the replica to apply the latest available version and check
   `last_error`.
3. Promote the replica:

   ```sql
   SELECT * FROM mdp_promote_replica();
   ```

   If replication is disconnected or errored, confirm fencing first and use:

   ```sql
   SELECT * FROM mdp_promote_replica(true);
   ```

4. Point clients at the promoted node (connection string, VIP, or DNS).
5. Keep the old primary stopped in writable mode.

Promotion stops the replica worker, releases read-only, increments the epoch,
and persists the primary role. A restart keeps the node primary.

The old primary cannot simply be restarted as a replica: its local state still
marks it as primary. To rejoin it, take a new metadata seed from the new primary,
replace its local metadata DB, and start it with `role: replica`.

Do not use the `force=true` promotion path unless the old primary is definitely
stopped or fenced.

## Failure behavior and limitations

- **Asynchronous replication.** The primary does not wait for a replica. RPO is
  the replication lag; recent commits can be lost if the primary fails before a
  replica applies them.
- **No automatic failover.** No leader election, quorum, Pacemaker resource
  agent, or automatic promotion is included.
- **MooseFS metadata master is a single point.** Its metalogger is a backup,
  not an automatic replacement. Test metadata restore separately.
- **Data files are not copied by MDTPDB.** MooseFS must make new files visible
  before metadata referencing them is applied. `verify_files` waits for the
  referenced files.
- **File retention risk.** If the primary deletes old files while a replica
  lags, the replica may still reference deleted files. Use filesystem
  snapshots/retention or keep replicas close.
- **No automatic re-seed.** `resync_required` means: stop the replica, take a
  new metadata snapshot on the primary, replace the replica metadata DB, and
  restart it.
- **Same server version.** Both nodes must run the same MDTPDB server/catalog
  schema version.
- **Read-only is server-wide.** It also applies to superusers. `SELECT`, SHOW,
  metadata commands, and temporary tables remain available.
- **No synchronous replication or multi-writer.** Promotion is always a manual
  operation.

## HA checklist

- [ ] Two independent failure domains (hosts/VMs), not two processes on one host.
- [ ] MooseFS installed and mounted at the same path on every node.
- [ ] MooseFS storage goal 2 and both chunk servers healthy.
- [ ] MooseFS metalogger running and metadata backups tested.
- [ ] Primary metadata DB, state, WAL, temp, query log, and snapshot registry on
      local disks.
- [ ] Replica has its own local `metadata_db` seeded from the primary.
- [ ] Primary and replica use the same `cluster_id`, different `node_id`s, and
      the same replication token.
- [ ] Replica uses the primary's Flight URI, not a separate HTTP replication
      endpoint.
- [ ] `mdp.replication_status` shows `lag_versions=0` and no `last_error`.
- [ ] Replica rejects writes with SQLSTATE `25006`.
- [ ] Clients have retry/reconnect logic and a plan for moving their endpoints.
- [ ] Old-primary fencing and re-seed procedure are documented.
- [ ] Backups of metadata and configuration are tested.

## Related documents

- [Catalog replication and read-only replicas](replication.md)
- [Configuration reference](configuration-reference.md)
- [Backup manifest and full backup](backup.md)
- [Deployment](deployment.md)
- [Administrator guide](admin-guide.md)
