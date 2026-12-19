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
> latency spikes are possible even with MDTPDB limits enabled.

## Requirements

- Linux x86_64;
- systemd 254+ for full cgroup delegation (`DelegateSubgroup=app`);
- Python 3.12 with `venv`;
- root privileges for installation.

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

```bash
tar -xzf mdtpdb-0.5.0-linux-x86_64.tar.gz
cd mdtpdb-0.5.0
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
- starts/restarts the service unless `--no-start` is passed.

Environment overrides: `MDTPDB_PREFIX`, `MDTPDB_CONFIG_DIR`, `MDTPDB_DATA_DIR`,
`MDTPDB_SERVICE_USER`, `MDTPDB_SERVICE_GROUP`, `MDTPDB_SERVICE_NAME`,
`MDTPDB_PYTHON`.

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
sudo mkdir -p /home/anton/mdtpdb-catalog-backups/systemd-$(date -u +%Y%m%dT%H%M%SZ)
sudo cp -a /home/anton/mdtpdb-data/system.db* /home/anton/mdtpdb-catalog-backups/systemd-*/
```

2. Create the host service account with the same UID/GID as the container
   (`10001`) if the data directories are owned by `10001`. This keeps Docker
   rollback possible and avoids a large recursive chown:

```bash
sudo groupadd --system --gid 10001 mdtpdb
sudo useradd --system --uid 10001 --gid mdtpdb --home-dir /opt/mdtpdb \
  --shell /usr/sbin/nologin --no-create-home mdtpdb
```

3. If the data is under a private home directory, allow the service account to
   traverse it (not list it):

```bash
sudo setfacl -m u:mdtpdb:x /home/anton
```

4. Make the old catalog paths available on the host. For the standard Docker
   layout:

```bash
sudo mkdir -p /app /data
sudo ln -sfn /home/anton/mdtpdb-data /app/data
sudo ln -sfn /home/anton/mdtpdb-parquet /data/parquet
```

5. Prepare `/etc/mdtpdb/server.yaml` from the old config before running the
   installer; the installer keeps an existing config. Change at least:

```yaml
metadata_db: /app/data/system.db
metadata_template: /etc/mdtpdb/catalog_template.duckdb
default_db_path: /app/data/main

sessions:
  storage_dir: /app/data/sessions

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
sudo MDTPDB_DATA_DIR=/home/anton/mdtpdb-data \
  MDTPDB_PYTHON=/opt/mdtpdb-python/cpython-3.12*/bin/python3.12 \
  ./install.sh --no-start
sudo systemctl start mdtpdb
```

Use `--no-start` so credentials and cgroup settings can be checked first. An
existing catalog keeps its users and data. If the catalog uses additional
absolute paths, create equivalent symlinks or adjust the deployment paths
without editing binary catalog files.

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

## Upgrade and uninstall

Upgrade by unpacking the new tarball and running `sudo ./install.sh` again.
The installer updates the wheelhouse, catalog template and unit file; it keeps
an existing `/etc/mdtpdb/server.yaml` and `/etc/mdtpdb/mdtpdb.env`.

Uninstall:

```bash
sudo systemctl disable --now mdtpdb
sudo rm /etc/systemd/system/mdtpdb.service
sudo systemctl daemon-reload
```

Data in `/var/lib/mdtpdb` and configuration in `/etc/mdtpdb` are intentionally
left in place. Remove them manually only after a backup.
