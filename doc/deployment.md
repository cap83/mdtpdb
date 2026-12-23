# Deployment

MDTPDB 0.6.1. This page covers running a published container, installing the
Linux tarball under systemd and installing the Windows build. Building from
sources is described in [Building from source](building-from-source.md).

## 1. Docker container

Requirements: Docker Engine 24+ and at least 1 GiB of shared memory for a small
number of concurrent sessions.

> The 0.6.1 quick release did not rebuild Docker Hub images; `:latest` remains
> at 0.6.0 until the next image build. Use the GitHub assets for 0.6.1.

### Basic run

```bash
docker run -d --name mdtpdb \
  --shm-size=1g \
  -p 5432:5432 -p 8815:8815 -p 127.0.0.1:9090:9090 \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0 \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest
```

Ports:

- `5432` — PostgreSQL wire;
- `8815` — Arrow Flight;
- `9090` — metrics, loopback by default.

The catalog (`data/system.db`) and parquet data live in the `/app/data`
volume.


### Default database

On a fresh data volume MDTPDB creates exactly one database:

- name: `main`
- schema: `public`
- path: `/app/data/main`

There is **no** database named `postgres`. PostgreSQL clients (including
DBeaver) often put `postgres` in the database field by default; change it to
`main` unless you deliberately created a different database.

To use a different name or location, set **both** `MDTPDB_DB_NAME` and
`MDTPDB_DB_PATH` before the first start (recommended). If both are omitted,
the configured defaults `main` / `data/main` are used. If only one is set,
the server logs a warning and falls back to the configured defaults for the
missing part.


### Existing Docker volume

If the volume already contains `data/system.db`, startup **does not reset or
rename** the catalog. All databases created previously remain visible; a
`postgres` database in DBeaver may therefore be a leftover from an older run,
not something the current image creates automatically.

With a non-empty catalog and no `MDTPDB_DB_NAME`/`MDTPDB_DB_PATH`, the server
does not create a new database. Setting those variables on an existing volume
only creates the named database if it is missing; it never renames or deletes
existing databases.

Inspect what is really present:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/main"   -c "SELECT datname FROM pg_database ORDER BY datname"
```

Then use the required name in DBeaver. To start from the documented clean
state, use a fresh volume (and keep the old one until its data is backed up).

### Custom ports and data directory

```bash
docker run -d --name mdtpdb \
  --shm-size=1g \
  -p 55432:5432 -p 58815:8815 -p 127.0.0.1:9091:9090 \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_DB_NAME=main \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v /srv/mdtpdb/data:/app/data \
  cap83/mdtpdb:latest
```

If the data directory is a bind mount, make it writable by uid/gid `10001`.

### Custom server configuration

```bash
docker run ... \
  -v /srv/mdtpdb/server.yaml:/app/config/server.yaml:ro \
  cap83/mdtpdb:latest
```

Bootstrap variables: `MDTPDB_USER`, `MDTPDB_PASSWORD`, `MDTPDB_DB_NAME`,
`MDTPDB_DB_PATH`, `MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE`. The bootstrap
user is always a superuser.

### Password change option

`MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE` controls the first-login password
change for the env-provisioned user:

- `0` / `false` — default; no forced change. This is recommended for Docker,
  Compose, CI and other non-interactive deployments.
- `1` / `true` — opt-in; the bootstrap user must change the password. It is
  intended to become the default closer to 1.0.

If the change is enabled, a client can still connect and open a SQL editor.
Before the password is changed, only session setup and PostgreSQL/catalog
metadata queries are allowed (`SET`, `SHOW`, `SELECT current_schema()`,
`SELECT 1`, `pg_catalog`, `information_schema`, etc.). User-table queries
return SQLSTATE `28000` with the password-change hint. Run in DBeaver:

```sql
ALTER USER current_user WITH PASSWORD 'new-secret';
```

After this succeeds, all normal queries work on the same connection; a
reconnect is optional.

On an existing volume the bootstrap credentials are ignored: they never reset
the password of an existing user. Change it explicitly with `ALTER USER`.
`MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE` applies only when the bootstrap user is
created.

### Docker Compose with the published image

The repository `docker-compose.yml` is a source-build helper (`build: .`,
`image: mdtpdb:dev`). For a published container, use a small compose file
that names the release image explicitly:

```yaml
services:
  mdtpdb:
    image: cap83/mdtpdb:latest
    shm_size: "1gb"
    ports:
      - "55432:5432"
      - "58815:8815"
      - "127.0.0.1:9090:9090"
    environment:
      MDTPDB_USER: admin
      MDTPDB_PASSWORD: secret
      MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE: "0"
    volumes:
      - mdtpdb-data:/app/data
volumes:
  mdtpdb-data:
```

```bash
docker compose -f compose.yaml up -d
docker compose -f compose.yaml logs -f mdtpdb
docker compose -f compose.yaml down
```

`shm_size: "1gb"` is required for more than one concurrent session.

### Verify the running container

```bash
docker exec mdtpdb python tools/smoke_test.py \
  grpc://127.0.0.1:8815 admin secret
```

The smoke test performs `health`, `login`, `select 42` and `logout`.

## 2. Linux tarball (systemd)

The release artifact is `mdtpdb-0.6.1-linux-x86_64.tar.gz` (with a matching
`.sha256`). It contains an offline wheelhouse with the MDTPDB-patched `riffq`,
the `install.sh` script and a systemd unit with cgroup v2 delegation. No Rust
toolchain or internet access is needed on the target host.

> **Production resource-isolation warning.** MDTPDB's cgroups, DuckDB limits,
> admission queue and parent-death watchdog govern MDTPDB's worker processes
> only. They cannot reserve CPU, RAM, page cache, disk I/O or network bandwidth
> when unrelated services on the same production host consume those resources.
> Run MDTPDB on a dedicated host, VM or container with reserved resources. If
> it must share a host, constrain the other services with systemd slices/cgroups
> and leave headroom for the kernel, coordinator, compaction and page cache;
> otherwise OOM kills and throttling can happen even with MDTPDB limits enabled.

**Antivirus/EDR exclusions.** Real-time scanning of large parquet files, the
catalog, the DML WAL and session temporary files adds latency and can cause
locks, timeouts or compaction/ingestion failures. If the host has antivirus,
EDR or another file scanner, exclude the trusted MDTPDB directories:
`/opt/mdtpdb`, `/etc/mdtpdb`, `/var/lib/mdtpdb` (or your custom data
directory), `/data/parquet` (or your external parquet directory) and
`/opt/mdtpdb-python` if standalone Python is used. If process exclusions are
supported, exclude the MDTPDB worker process tree as well. Do not disable
antivirus globally; allow only the trusted MDTPDB paths and processes.

Sizing starting point: `max_sessions` is a logical-session cap, not a target for
concurrent heavy queries. Set `max_active_operations` to the concurrency the
host can really sustain, set `memory_per_session_mb`/`threads_per_session`
explicitly, and set `max_sessions_per_user` for shared servers. `temp_root` is
the shared root for session DuckDB files and DuckDB spill; point it at a
separate disk if needed. `workers.process_memory_mb` and
`workers.cgroup_memory_mb` default to `0`; that means operation without hard
memory limits (unsafe mode). After measuring peak usage, set limits with
headroom. An example for a dedicated 24 CPU / 32 GiB host is in the installed
`README-INSTALL.md`. Start conservative, change one dimension at a time, and
inspect `mdp.resources`,
`mdp.active_queries`, `mdp.dml_queue`, cgroup `memory.events` and service logs.

Requirements: Linux x86_64, Python 3.12 with `venv`, systemd, and root access.
For full cgroup delegation, systemd 254+ is required.

```bash
sha256sum -c mdtpdb-0.6.1-linux-x86_64.tar.gz.sha256
tar -xzf mdtpdb-0.6.1-linux-x86_64.tar.gz
cd mdtpdb-0.6.1
sudo ./install.sh
```

The installer defaults to:

```text
application: /opt/mdtpdb
config:      /etc/mdtpdb/server.yaml
data:        /var/lib/mdtpdb
unit:        /etc/systemd/system/mdtpdb.service
service user: mdtpdb
```

It installs the wheelhouse into `/opt/mdtpdb/.venv`, installs and enables the
systemd unit and starts the service. Pass `--no-start` to configure credentials
before the first start.

The service unit contains `Delegate=yes`, `DelegateSubgroup=app`,
`MemoryAccounting=yes` and sets `workers.cgroup_root` to
`/sys/fs/cgroup/system.slice/mdtpdb.service`. Add memory limits in
`/etc/mdtpdb/server.yaml`:

```yaml
workers:
  process_memory_mb: 1024
  cgroup_memory_mb: 8192
```

Restart the service after changing the config. Verify the cgroup leaves and
logs:

```bash
sudo systemctl restart mdtpdb
find /sys/fs/cgroup/system.slice/mdtpdb.service -maxdepth 2 \
  -type d -name 'mdtpdb-*'
sudo journalctl -u mdtpdb | grep -i cgroup
```

On systemd older than 254, or when the host does not delegate the subtree,
clear `workers.cgroup_root`; the server still works with DuckDB limits and the
parent-death watchdog. The cgroup layer limits memory and provides lifecycle
containment; it does not limit CPU, I/O or PIDs.

### Reusing existing Docker data

If the catalog was created in Docker, managed table paths may be absolute
`/app/data/...` paths and external tables may point at `/data/parquet/...`.
Stop the Docker container, back up the catalog, and keep those host paths
available with compatibility symlinks (or equivalent mount points):

```bash
sudo setfacl -m u:mdtpdb:x /home/anton   # only needed if data is under a home directory
sudo mkdir -p /app /data
sudo ln -sfn /home/anton/mdtpdb-data /app/data
sudo ln -sfn /home/anton/mdtpdb-parquet /data/parquet
```

Create the host service account with the container's UID/GID (`10001`) when
the data is owned by `10001`. Copy the old `server.yaml` to
`/etc/mdtpdb/server.yaml` before installation, rewrite its data paths, keep
the published `pg_port`/`flight_port` values, set `workers.cgroup_root` to
`/sys/fs/cgroup/system.slice/mdtpdb.service`, and run the installer with the
existing data directory:

```bash
sudo MDTPDB_DATA_DIR=/home/anton/mdtpdb-data MDTPDB_WORKING_DIR=/app \
  ./install.sh --no-start
sudo systemctl start mdtpdb
```

The installer keeps an existing `server.yaml` and catalog; it does not reset
users or data. Set `MDTPDB_WORKING_DIR=/app` for a Docker-origin catalog with
relative `data/...` paths; otherwise table reads fail with `No files found`.
The full commands, including standalone Python 3.12 setup, are in the tarball's
`README-INSTALL.md`.

A fresh catalog has no users. Before exposing the service, set bootstrap
credentials in `/etc/mdtpdb/mdtpdb.env` (`MDTPDB_USER`, `MDTPDB_PASSWORD`,
`MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0`) and restart the service. On an
existing installation change passwords with `ALTER USER`.

Service management and verification:

```bash
sudo systemctl status mdtpdb
sudo journalctl -u mdtpdb -f
python3 /opt/mdtpdb/tools/smoke_test.py grpc://127.0.0.1:8815 admin '<password>'
```

Upgrades keep `/etc/mdtpdb/server.yaml` and `/etc/mdtpdb/mdtpdb.env`; the
wheelhouse, catalog template and unit file are refreshed. See the installed
`README-INSTALL.md` for details, including uninstall steps.

## 3. Windows installer

> **0.6.1 Windows installers are signed with a self-signed certificate.**
> Windows shows an "Unknown publisher" warning until the public certificate
> is trusted. Verify the published SHA-256 checksums before running.

Installers are attached to the GitHub release:

- [`MDTPDB-Setup-0.6.1.exe`](https://github.com/cap83/mdtpdb/releases/download/v0.6.1/MDTPDB-Setup-0.6.1.exe)
  — per-user installation, no administrator rights;
- [`MDTPDB-AllUsers-Setup-0.6.1.exe`](https://github.com/cap83/mdtpdb/releases/download/v0.6.1/MDTPDB-AllUsers-Setup-0.6.1.exe)
  — Program Files, ProgramData and the `MDTPDB` Windows service; requires UAC.

Public signing certificate:
[`MDTPDB-SelfSigned-CodeSigning.cer`](https://github.com/cap83/mdtpdb/releases/download/v0.6.1/MDTPDB-SelfSigned-CodeSigning.cer).

The installers are signed with a self-signed code-signing certificate; Windows
shows an "Unknown publisher" warning until the public certificate
(`MDTPDB-SelfSigned-CodeSigning.cer`) is imported into `Trusted Root
Certification Authorities` and `Trusted Publishers` for the current user.
A self-signed certificate only proves possession of that certificate; it is not
a publicly trusted CA signature.

### Per-user installer

The per-user installer:

- installs into `%LOCALAPPDATA%\Programs\MDTPDB`;
- copies `config\server.yaml` and `config\catalog_template.duckdb`;
- creates a Start Menu shortcut;
- keeps `data\` and the edited config on uninstall;
- starts the server after installation (optional checkbox).

Defaults: PostgreSQL `5432`, Flight `8815`, metrics `127.0.0.1:9090`. Edit
`config\server.yaml` before starting if ports are busy. Data is stored in
`data\` inside the installation folder. Metrics are loopback-only, so no
firewall rule is added.

### All-users installer

The all-users installer requires administrator rights and:

- installs into `%ProgramFiles%\MDTPDB`;
- keeps config and data in `%ProgramData%\MDTPDB`:
  - `server.yaml` — editable config;
  - `config\catalog_template.duckdb`;
  - `data\` — catalog, parquet data and session files;
  - `logs\service.log` — service output;
- installs NSSM and registers the `MDTPDB` Windows service with automatic
  startup;
- adds inbound firewall rules for PostgreSQL and Flight; metrics stay on
  loopback;
- shows a ports page (`5432`, `8815`, metrics `9090` by default);
- keeps `%ProgramData%\MDTPDB` on uninstall.

Unattended installation example:

```powershell
MDTPDB-AllUsers-Setup-0.6.1.exe /VERYSILENT /SUPPRESSMSGBOXES `
    /PGPORT=55432 /FLIGHTPORT=58815 /METRICSPORT=9090
```

Service management:

```powershell
sc.exe query MDTPDB
sc.exe stop MDTPDB
sc.exe start MDTPDB
```

Change ports or data locations in `%ProgramData%\MDTPDB\server.yaml` and
restart the service.

### Antivirus/EDR exclusions on Windows

If Windows Defender, another antivirus or EDR scans files in real time, exclude
the MDTPDB installation and data directories. Scanning large parquet files, the
catalog, the DML WAL and session temporary files adds latency and can cause
file-sharing violations, timeouts or compaction/ingestion failures:

- per-user install: `%LOCALAPPDATA%\Programs\MDTPDB` (including `data\`);
- all-users install: `%ProgramFiles%\MDTPDB` and `%ProgramData%\MDTPDB`;
- if process exclusions are supported: the `mdtpdb.exe` worker process tree;
- any custom external parquet folder used by registered external tables.

Windows Defender example (run in an elevated PowerShell only after checking the
paths for your installation):

```powershell
Add-MpPreference -ExclusionPath "$env:LOCALAPPDATA\Programs\MDTPDB"
Add-MpPreference -ExclusionPath "$env:ProgramFiles\MDTPDB"
Add-MpPreference -ExclusionPath "$env:ProgramData\MDTPDB"
Add-MpPreference -ExclusionProcess "mdtpdb.exe"
```

Do not disable antivirus globally; allow only the trusted MDTPDB paths and
processes. The exact syntax depends on the security product.

### First connection on Windows

A fresh installation has no catalog users (open access). For a network-facing
installation, create an administrator before exposing the ports:

```sql
CREATE USER admin WITH PASSWORD 'change-me' SUPERUSER;
```

Then connect to the PostgreSQL port with the chosen credentials and change the
initial password on first login.
