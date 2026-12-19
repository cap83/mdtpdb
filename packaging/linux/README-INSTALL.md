# MDTPDB Linux installation (systemd)

This tarball installs MDTPDB as a native Linux systemd service. It includes a
wheelhouse with the MDTPDB-patched `riffq`; no Rust toolchain or internet access
is needed on the target host.

## Requirements

- Linux x86_64;
- systemd 254+ for full cgroup delegation (`DelegateSubgroup=app`);
- Python 3.12 with `venv`;
- root privileges for installation.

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
