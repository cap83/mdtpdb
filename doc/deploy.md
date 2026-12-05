# Deployment and Testing on Linux

MDTPDB — Metadata-Driven Tabular Platform, DuckDB Backend.

> **Early stage of development.** The project is not recommended for production:
> the API, catalog schema and formats may change; there are no guarantees of
> stability or security. This section describes a test deployment.

For now the main scenario is a Docker container: it pins the Python version and
dependencies and works the same on any Linux host.

## 1. Requirements

- Docker Engine 24+ (verified on 29.9.3) with the `docker compose` plugin;
- access to PyPI during the build (duckdb, pyarrow, riffq, sqlglot, pandas, PyYAML);
- for running — at least 1 GiB of `/dev/shm` per couple of sessions (see below).

## 2. Build and Tests

```bash
cd mdtpdb
docker build -t mdtpdb:dev .

# full test suite inside the container
docker run --rm mdtpdb:dev python -m pytest tests -q
```

The `Dockerfile` installs the package from `pyproject.toml` (`pip install .`), so
the dependencies are pinned in one place. The tests are included in the image and run
without network access.

The image runs as the unprivileged user `mdtpdb`
(uid/gid `10001`); `/app/data` and `/app/.pytest_work` belong to it, so
both the server and the tests write only to their own directories.

## 3. Starting the Server

```bash
docker run -d --name mdtpdb \
  --shm-size=1g \
  -p 5432:5432 -p 8815:8815 -p 127.0.0.1:9090:9090 \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v mdtpdb-data:/app/data \
  mdtpdb:dev
```

Ports: `5432` — PostgreSQL wire, `8815` — Arrow Flight, `9090` — metrics
(loopback by default). The catalog and data
live in the `/app/data` volume (`data/system.db`, database directories). The volume is created with
the owner `mdtpdb`, so the container does not require root.

Verification:

```bash
docker exec mdtpdb python tools/smoke_test.py grpc://127.0.0.1:8815 admin secret
docker exec mdtpdb python -m pytest tests -q
```

`tools/smoke_test.py` performs `health`, `login`, `select 42` and `logout` — it is also
used as the healthcheck in `docker-compose.yml`.

## 4. docker compose

```bash
docker compose up -d --build
docker compose logs -f mdtpdb
docker compose exec mdtpdb python -m pytest tests -q
docker compose down
```

In `docker-compose.yml`:

- `shm_size: "1gb"` — **mandatory**: a session reserves 4 slots × 8 MiB
  of shared memory, while Docker by default provides 64 MiB; without this the second
  session crashes;
- ports `55432`/`58815`/`9090` on the host (to avoid a conflict with a local
  PostgreSQL), standard ones inside;
- the `mdtpdb-data` volume for the catalog and parquet;
- `restart: unless-stopped` and a healthcheck.

## 5. Configuration

The config is `config/server.yaml` inside the image. To use your own file:

```bash
docker run ... -v /srv/mdtpdb/server.yaml:/app/config/server.yaml:ro mdtpdb:dev
```

One-time bootstrap variables: `MDTPDB_USER`, `MDTPDB_PASSWORD`,
`MDTPDB_SUPERUSER`, `MDTPDB_DB_NAME`, `MDTPDB_DB_PATH`.

## 6. What to Check on Linux

1. `pytest` — 153 tests; additionally make sure there are no skips caused by the OS.
2. Smoke: `health` + `select 42` via Flight.
3. PostgreSQL: `psql -h 127.0.0.1 -p 55432 -U admin -d postgres` —
   `CREATE DATABASE`, `CREATE EXTERNAL TABLE`, `SELECT`, `GRANT`.
4. Loading via Flight (`do_put`) and querying the loaded table.
5. Compaction: Flight action `compact` and `mdtpdb.resources`.
6. Monitoring: `mdtpdb.sessions` / `session_metrics` during a query.
7. Resources: session limit (`53300`), `SET mdtpdb_*`, `os` mode.

## 7. Linux Specifics

- `multiprocessing` uses `spawn`; the server is started as the script
  `src/server.py`, so child processes import `__main__` from the file —
  this works, but the server must be started specifically as a file, not via `python -c`.
- `SharedMemory` on Linux lives in `/dev/shm`; the volume size is set by
  `--shm-size` (Docker) or `--shm-size` in compose.
- `core/proc_io.py` on Linux reads `/proc/self/io` — the metrics
  `session_metrics.read_bytes/write_bytes` work.
- Paths in the config and catalog are POSIX (`/app/data`); Windows paths in the data
  are not used.
- `riffq==0.4.1`: on Windows there is a ready-made cp312 wheel, on Linux there is no
  cp312 wheel. The Dockerfile builds riffq from sdist in a separate Rust stage
  (`python:3.12-slim` + rustup), so the first `docker build` takes
  several minutes; CI installs Rust before `pip install .`.

## 8. Limitations of the Current Deployment

- one server process and one catalog file: there is no horizontal
  scaling;
- the container runs as `mdtpdb` (uid 10001), but `/app` also belongs to it —
  this is needed for `.pytest_work`. For production you can make the code read-only and
  run the tests in a separate image;
- `riffq` listens on the PG port without TLS — do not expose it to the internet;
- the catalog and data are a shared volume; backup is done at the volume level
  (`docker run --rm -v mdtpdb-data:/data ... tar`).

## 9. Verified on Linux

Host: Manjaro, kernel 6.18, 12 CPU, 14 GiB RAM, Docker 29.9.3 (legacy builder,
the `docker compose` plugin is not installed — started via `docker run`).

| Check | Result |
|---|---|
| `docker build -t mdtpdb:dev .` | image built; riffq 0.4.1 is built from sdist in the Rust stage (~10 min on 12 CPU) |
| `docker run --rm mdtpdb:dev python -m pytest tests -q` | **219 passed** (3.9 s) |
| `docker run --rm mdtpdb:dev id -u` | `10001` (non-root) |
| `docker compose up -d --no-build`, healthcheck | `healthy`, ports `55432`/`58815` reachable from outside |
| `docker compose exec mdtpdb python -m pytest tests -q` | **219 passed** (3.8 s, as `mdtpdb`) |
| DBeaver query `pg_namespace` + `pg_description` with `::REGCLASS` | 5 rows, no DataFusion error |
| `current_schema()` | `public` |
| `pg_catalog.pg_get_keywords()` (DBeaver autocomplete) | 0 rows, no error (compatibility stub) |
| Query cancellation: `mdtpdb_cancel('<sid>')` / Flight `cancel` | long query → `57014`, session alive; idle → `cancelled=false`; unknown id → `42704` |
| `docker compose exec mdtpdb sh -c 'touch /app/data/x'` | the volume belongs to `mdtpdb:mdtpdb` |
| `docker run --shm-size=1g ...` + `tools/smoke_test.py` | `SMOKE OK: version=0.0.5` |
| PG: `CREATE DATABASE`, `CREATE EXTERNAL TABLE`, `CREATE VIEW`, `SHOW TABLES` | works |
| Privileges: `SET mdtpdb_threads` without `CONNECT` → `42501`, after the grant → `requested` | works |
| `mdtpdb.resources` | `(shares=5, threads_per_share=2, active_queries=0)` |
| Flight `do_put` + query; PG sees the loaded table | works |
| Session limit: the 9th session at `max_sessions=8` | `53300` |
| Compaction: 4 files → merged, 400 rows, old files wait for `grace_seconds` | works |
| Monitoring: `sessions` (`idle`/`running`), JOIN with `session_metrics` | works |

No Linux-specific failures were found: `spawn`, `/dev/shm`, `/proc/self/io`
and paths work as expected.

### A Note About DNS on This Host

On 192.168.0.195 the container DNS (the router's resolver `192.168.0.1`) periodically
fails to resolve `files.pythonhosted.org`, although on the host itself and via
`--dns 8.8.8.8` everything works. That is why `docker compose up --build` on this
host failed at the `pip install` step; compose was tested as
`docker compose up -d --no-build` with a non-root image built from the already
existing `mdtpdb:dev`. In CI (GitHub Actions) the network is normal, and the build runs
with the standard `docker build`.

## 10. CI

`.github/workflows/ci.yml` (GitHub Actions):

- **tests** job: Python 3.12, `pip install .`, `pytest -q`;
- **docker** job: `docker build`, check `id -u == 10001`, `pytest` inside
  the image, starting the server, waiting for the smoke test, logs and cleanup.

Triggers: `push`, `pull_request`, `workflow_dispatch`. The YAML has been verified locally
(`yaml.safe_load`), but has not yet run in GitHub Actions — the repository is still
local.
