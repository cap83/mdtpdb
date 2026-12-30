# MDTPDB Linux installation (systemd)

This tarball installs MDTPDB as a native Linux systemd service. It includes a
wheelhouse with the MDTPDB-patched `riffq`; no Rust toolchain or internet access
is needed on the target host.

> **Production resource-isolation warning.** MDTPDB's cgroups, DuckDB limits,
> admission queue and parent-death watchdog govern **MDTPDB's own worker
> processes only**. They cannot reserve CPU, RAM, page cache, disk I/O or
> network bandwidth if unrelated services run on the same production host and
> consume those resources. For predictable production behavior, run MDTPDB on a
> dedicated host, VM or container with reserved CPU and memory. If it must
> share a host, put the other services in constrained systemd slices/cgroups
> and leave explicit headroom for the kernel, MDTPDB's coordinator, compaction
> and page cache. Otherwise OOM kills, CPU starvation, disk throttling and
> latency spikes are possible even with MDTPDB limits enabled. In particular,
> without `workers.process_memory_mb` and cgroup/Job Object memory limits,
> MDTPDB runs in an **unsafe mode**: DuckDB `memory_limit` is not a hard OS
> process cap, sessions may overcommit, and the OS must arbitrate.

## Requirements

- Linux x86_64;
- systemd 254+ for full cgroup delegation (`DelegateSubgroup=app`);
- Python 3.12 with `venv`;
- root privileges for installation.

### Antivirus and endpoint security

If the server has an antivirus, EDR or other real-time file scanner, configure
exclusions for the MDTPDB directories. Scanning large parquet files, the
catalog, the DML WAL and session temporary files adds latency and can cause
locks, timeouts or compaction/ingestion failures. Typical Linux exclusions:

```text
/opt/mdtpdb                 # application and Python virtual environment
/etc/mdtpdb                 # configuration
/var/lib/mdtpdb             # catalog, managed parquet, sessions and WAL
/data/parquet               # external parquet folder, if used
/opt/mdtpdb-python          # standalone Python 3.12, if installed
/srv/mdtpdb-data     # custom data directory used on this host
/srv/mdtpdb-parquet  # custom external parquet directory
```

If the product supports process exclusions, exclude the Python runtime and
MDTPDB worker process tree as well. Do not disable antivirus globally; allow
only the trusted MDTPDB paths and process tree. Add your actual custom data
and external-table directories if they differ from the defaults above.

On distributions without a `python3.12` package, install a standalone 3.12
build outside a private home directory and point the installer at it, for
example:

```bash
sudo uv python install 3.12 --install-dir /opt/mdtpdb-python
sudo MDTPDB_PYTHON=/opt/mdtpdb-python/cpython-3.12*/bin/python3.12 \
  ./install.sh
```

Older systemd still works, but cgroup delegation may be unavailable and MDTPDB
falls back to the parent-death watchdog. See `doc/cgroup-administration.md` in
the tarball.

## Install

Replace `<version>` with the archive version in the commands below.

```bash
tar -xzf mdtpdb-<version>-linux-x86_64.tar.gz
cd mdtpdb-<version>
sudo ./install.sh
```

Installer defaults:

```text
application: /opt/mdtpdb
config:      /etc/mdtpdb/server.yaml
data:        /var/lib/mdtpdb
systemd:     /etc/systemd/system/mdtpdb.service
service user: mdtpdb
```

`install.sh`:

- creates the `mdtpdb` system user and directories;
- installs the wheelhouse offline into `/opt/mdtpdb/.venv`;
- creates `/etc/mdtpdb/server.yaml` and the catalog template;
- installs and enables `mdtpdb.service`;
- installs `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md` and `licenses/`;
- starts/restarts the service unless `--no-start` is passed.

Environment overrides: `MDTPDB_PREFIX`, `MDTPDB_CONFIG_DIR`, `MDTPDB_DATA_DIR`,
`MDTPDB_WORKING_DIR`, `MDTPDB_SERVICE_USER`, `MDTPDB_SERVICE_GROUP`,
`MDTPDB_SERVICE_NAME`, `MDTPDB_PYTHON`. The service working directory defaults
to the data directory; set it to the original working directory when reusing a
catalog whose paths are relative (for example `/app` for Docker data).

## First start and credentials

A fresh catalog has no users. Before exposing the service on a network, set
bootstrap credentials in `/etc/mdtpdb/mdtpdb.env`:

```bash
sudo editor /etc/mdtpdb/mdtpdb.env
```

```dotenv
MDTPDB_USER=admin
MDTPDB_PASSWORD=change-me
MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0
```

Then:

```bash
sudo systemctl restart mdtpdb
```

The environment file is read by systemd as root and is not world-readable.
The bootstrap credentials apply only when the catalog has no users; on an
existing installation change passwords with `ALTER USER`.

## Service management

```bash
systemctl status mdtpdb
systemctl restart mdtpdb
journalctl -u mdtpdb -f
```

Ports: PostgreSQL `5432`, Arrow Flight `8815`, metrics `127.0.0.1:9090`.
Edit `/etc/mdtpdb/server.yaml` to change ports, TLS, S3 or limits, then restart
the service.

Quick verification:

```bash
python3 /opt/mdtpdb/tools/smoke_test.py grpc://127.0.0.1:8815 admin '<password>'
```

## Reusing existing Docker data

A catalog created in Docker may contain absolute paths such as `/app/data/...`
for managed tables and `/data/parquet/...` for external tables. Keep those old
paths available when moving the service to the host; do not edit the catalog
files manually. The install does not need to copy the data directories.

1. Stop the Docker container and back up the catalog (and WAL/state file):

```bash
docker stop mdtpdb
sudo mkdir -p /srv/mdtpdb-catalog-backups/systemd-$(date -u +%Y%m%dT%H%M%SZ)
sudo cp -a /srv/mdtpdb-data/system.db* /srv/mdtpdb-catalog-backups/systemd-*/
```

2. Create the host service account with the same UID/GID as the container
   (`10001`) if the data directories are owned by `10001`. This keeps Docker
   rollback possible and avoids a large recursive chown:

```bash
sudo groupadd --system --gid 10001 mdtpdb
sudo useradd --system --uid 10001 --gid mdtpdb --home-dir /opt/mdtpdb \
  --shell /usr/sbin/nologin --no-create-home mdtpdb
```

3. If the data directory's parent is not traversable by the service account,
   allow it to traverse that parent (not list it):

```bash
sudo setfacl -m u:mdtpdb:x /srv
```

4. Make the old catalog paths available on the host. For the standard Docker
   layout:

```bash
sudo mkdir -p /app /data
sudo ln -sfn /srv/mdtpdb-data /app/data
sudo ln -sfn /srv/mdtpdb-parquet /data/parquet
```

5. Prepare `/etc/mdtpdb/server.yaml` from the old config before running the
   installer; the installer keeps an existing config. Change at least:

```yaml
metadata_db: /app/data/system.db
metadata_template: /etc/mdtpdb/catalog_template.duckdb
default_db_path: /app/data/main
temp_root: /app/data/tmp

workers:
  cgroup_root: /sys/fs/cgroup/system.slice/mdtpdb.service

# Keep the published Docker ports if clients should not be reconfigured.
pg_port: 55450
flight_port: 58850
```

For external metrics access, set `metrics.host: 0.0.0.0` and `metrics.port:
59090`; otherwise keep the default loopback binding. The target catalog paths
must match the paths stored in the catalog; `/app/data` and `/data/parquet`
above are those compatibility paths.

6. Install with the existing data directory, then start the service:

```bash
sudo MDTPDB_DATA_DIR=/srv/mdtpdb-data \
  MDTPDB_WORKING_DIR=/app \
  MDTPDB_PYTHON=/opt/mdtpdb-python/cpython-3.12*/bin/python3.12 \
  ./install.sh --no-start
sudo systemctl start mdtpdb
```

Use `--no-start` so credentials and cgroup settings can be checked first. An
existing catalog keeps its users and data. If the catalog uses additional
absolute paths, create equivalent symlinks or adjust the deployment paths
without editing binary catalog files. A Docker-created catalog may store
managed table paths relative to `/app` (for example `data/...`); in that case
`MDTPDB_WORKING_DIR=/app` is required even if `MDTPDB_DATA_DIR` points to the
host bind-mount directory, otherwise table reads fail with `No files found`.

## cgroup v2

The installed unit contains:

```ini
Delegate=yes
DelegateSubgroup=app
MemoryAccounting=yes
ProtectControlGroups=no
```

and the generated config points `workers.cgroup_root` at the service's unit
cgroup:

```yaml
workers:
  cgroup_root: /sys/fs/cgroup/system.slice/mdtpdb.service
  process_memory_mb: 0
  cgroup_memory_mb: 0
```

With that root, MDTPDB normally succeeds in creating leaf cgroups immediately.
Set `workers.process_memory_mb` for a per-worker hard memory limit and
`workers.cgroup_memory_mb` for an aggregate limit over all child leaves, then
restart the service. The aggregate limit needs the `memory` controller and a
writable delegated cgroup; failures fall back to the watchdog and are logged.

Verify after start:

```bash
find /sys/fs/cgroup/system.slice/mdtpdb.service -maxdepth 2 \
  -type d -name 'mdtpdb-*'
journalctl -u mdtpdb | grep -i cgroup
```

On systemd older than 254, or when another runtime does not delegate the
subtree, clear `workers.cgroup_root` and leave cgroup mode disabled. The server
still works with DuckDB limits and the parent-death watchdog. cgroups provide
memory/containment; CPU, I/O and PIDs are not limited by MDTPDB's cgroup layer.

## Production tuning starting point

`max_sessions: 50` is a **connection/logical-session cap**, not permission to run
50 heavy queries concurrently. Size the heavy-operation concurrency first, then
set the session cap above it. The key controls are:

- `sessions.max_active_operations` — global admission limit for interactive
  queries, DML execution, ingestion streams and compaction merges; `0` disables
  admission. Set this to what the host can actually run concurrently.
- `sessions.memory_per_session_mb` and `sessions.threads_per_session` — explicit
  per-session DuckDB limits. Set them for predictable production behavior;
  `0` means automatic sizing: threads come from usable physical cores, and
  memory is `worker_memory * threads / physical_cores`. The worker memory is
  `workers.process_memory_mb` when set, otherwise `workers.cgroup_memory_mb`,
  otherwise 80% of host RAM (20% is left for the control plane).
- `temp_root` — root for session DuckDB files and spill files. Point it at a
  separate disk when spill must not share space with managed parquet data.
- `workers.process_memory_mb` — per-execution-worker OS memory cap (SQL, DML,
  ingestion, compaction merge); `workers.cgroup_memory_mb` is an aggregate cap
  over all child cgroup leaves. Both are optional and independent of DuckDB
  limits. Start with `0`; measure peak usage, then set a limit with headroom.
  Service/gateway processes have leaves but do not receive `process_memory_mb`;
  the coordinator is outside the worker cgroup leaves. The aggregate cap
  includes page cache and service leaves, so do not set it so low that normal
  workloads OOM.
- `sessions.max_sessions_per_user` — optional per-user limit; for a shared
  server set something like `10` instead of `0` so one user cannot occupy all
  50 sessions.

Example starting point for a dedicated **24 CPU / 32 GiB** host (adjust after
measuring your workload; it is not a universal recipe):

```yaml
sessions:
  max_sessions: 50
  max_sessions_per_user: 10
  max_active_operations: 8
  memory_per_session_mb: 2048
  threads_per_session: 2
  idle_timeout_seconds: 900

workers:
  cgroup_root: /sys/fs/cgroup/system.slice/mdtpdb.service
  process_memory_mb: 0       # enable after measuring worker peak RSS
  cgroup_memory_mb: 0        # try e.g. 24576 only after measuring aggregate use

dml:
  max_parallel_workers: 2
  worker_memory_mb: 1024
```

The example caps the eight allowed concurrent operations at 2 GiB each. These
limits are not reservations: sessions compete first-come-first-served and can
overcommit. For an 8-16 GiB host start with 512-1024 MiB per session and 1-2
threads per session. Remember that DML, ingestion and compaction also count
toward `max_active_operations`. Without `workers.process_memory_mb` or cgroup
limits, the 20% control-plane headroom is only a sizing convention; see the
safety warning above.

Other settings worth tuning:

- `dml.max_parallel_workers` (default 4), `dml.worker_memory_mb` (default 512),
  `ingestion.worker_processes` (default 2), `compaction.merge_memory_mb` and
  `compaction.merge_threads` — bound data-worker memory and CPU;
- `compaction.enabled: true` with `defer_if_dml_pending: true` — keep merging
  active but let DML progress; check `compaction_runs`/`compaction_errors`;
- `sessions.idle_timeout_seconds` — release idle DuckDB workers; `0` keeps them
  forever;
- put catalog, parquet data and backups on storage with free space; compaction
  needs temporary space. Monitor `mdp.database_sizes`, `mdp.table_sizes`,
  `mdp.resources`, `mdp.active_queries`, `mdp.dml_queue`, `mdp.system_metrics`,
  and cgroup `memory.current`/`memory.events`.

Do not apply all limits at their minimum at once. Change one dimension, restart
the service, verify with real load, and inspect OOM/eviction counters and logs.
cgroups can kill an offending worker, but they cannot replace proper capacity
planning or isolate you from co-located services that consume host resources.

## Upgrade and uninstall

Upgrade by unpacking the new tarball and running `sudo ./install.sh` again.
The installer updates the wheelhouse, catalog template and unit file; it keeps
an existing `/etc/mdtpdb/server.yaml` and `/etc/mdtpdb/mdtpdb.env`. When
upgrading from a version with the old share model, add `temp_root` (for example
`/var/lib/mdtpdb/tmp`) and remove the obsolete `sessions.storage_dir`,
`sessions.resource_shares` and `sessions.memory_fraction` keys; session files
are temporary, so no data migration is needed.

Uninstall:

```bash
sudo systemctl disable --now mdtpdb
sudo rm /etc/systemd/system/mdtpdb.service
sudo systemctl daemon-reload
```

Data in `/var/lib/mdtpdb` and configuration in `/etc/mdtpdb` are intentionally
left in place. Remove them manually only after a backup.
