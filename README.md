# MDTPDB

<img src="assets/mascot-0.1.10.jpg" alt="MDTPDB duck and PostgreSQL elephant" width="420" align="right">

**Metadata-Driven Tabular Platform, DuckDB Backend** — an analytical database
that speaks PostgreSQL on the client side, ingests data over Arrow Flight and
stores table data as parquet. A DuckDB catalog defines tables, file locations
and privileges; SQL is rewritten from that catalog before it reaches the
per-session DuckDB engine.

[![GitHub release](https://img.shields.io/github/v/release/cap83/mdtpdb)](https://github.com/cap83/mdtpdb/releases/latest)
[![Docker pulls](https://img.shields.io/docker/pulls/cap83/mdtpdb)](https://hub.docker.com/r/cap83/mdtpdb)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

Version: **0.1.10** — stable release series.

> [!WARNING]
> **Early-stage project.** MDTPDB is under active development and is **not
> recommended for production use**. APIs, the catalog schema, SQL behavior and
> on-disk formats may change without notice, and no stability or security
> guarantees are provided yet.

## Keywords

OLAP database · analytical SQL engine · Parquet query engine ·
PostgreSQL-compatible server · Arrow Flight ingestion · DuckDB-backed analytics

## Why this project exists

DuckDB is an excellent analytical engine: it uses **columnar storage**, delivers
strong performance for scans, aggregations and joins, and ships a very rich set
of SQL functions and types. That combination is exactly what this project wants
to use.

The gap is not the query engine, but the database layer around it: a durable
catalog, parquet-backed tables, network access for ordinary SQL clients,
data ingestion over Arrow Flight, per-user isolation and privilege checks.
MDTPDB keeps DuckDB as the execution engine and adds those pieces, so a
PostgreSQL client can work with analytical data without every user having to
open the same embedded DuckDB file.

### Built on existing components

The project deliberately reuses mature components instead of reimplementing
low-level infrastructure:

- **riffq** — PostgreSQL wire protocol, prepared statements and catalog
  emulation;
- **DuckDB** — query execution, catalog metadata and local session databases;
- **pyarrow / parquet** — Arrow data interchange and columnar storage;
- **sqlglot** — SQL parsing, validation and rewriting;
- **Python 3.12** — the orchestration, session protocol and catalog logic.

As a result, almost all project code is high-level Python and stays small
enough to audit and extend. The performance-critical work — protocol handling,
DuckDB execution and Arrow/parquet IO — happens inside the native libraries.
The trade-off is that deep protocol or planner changes require changes in
riffq or DuckDB rather than in MDTPDB itself.

## Why MDTPDB?

### Not a plain DuckDB server

A "DuckDB server" usually exposes one DuckDB database file: one schema tree, one
set of tables, one storage model, and often one shared process.

MDTPDB adds a database layer around DuckDB:

- a persistent **catalog** with multiple databases, schemas, tables, views and
  grants;
- table data as **folders of parquet files**, not as a single DuckDB file;
- **SQL rewriting**: `SELECT ... FROM sales` becomes
  `read_parquet('.../sales/*.parquet')` before execution;
- **per-session processes**, each with its own DuckDB engine, temporary tables
  and resource limits;
- **Arrow Flight `do_put`** as the ingestion path, plus catalog DDL and
  PostgreSQL-style privileges;
- **DuckDB database import**: copy a standalone `.duckdb` file into a new
  parquet-backed database with `mdtpdb_import_duckdb(...)`;
- **PostgreSQL-style roles**: `CREATE ROLE`, `GRANT role TO user`, and
  privilege inheritance for user groups;
- session lifecycle management: idle suspension, cancellation, monitoring and
  compaction.

In short: DuckDB is the query engine; MDTPDB is the database, catalog and
storage layer around it.

### Not a PostgreSQL proxy

A PostgreSQL proxy (pgbouncer, a forwarding gateway, or a foreign-data wrapper)
connects to an **existing PostgreSQL server** and forwards SQL to it.

MDTPDB does not connect to PostgreSQL upstream. It *is* the database: the
PostgreSQL wire protocol is a frontend for compatibility with psql, DBeaver and
BI tools. Queries are executed by DuckDB over parquet, not by PostgreSQL.
MDTPDB also has no transactions: `BEGIN`/`COMMIT`/`ROLLBACK` are accepted but do
nothing. For the same reason it is not a drop-in replacement for every
PostgreSQL feature; see the
[SQL reference](doc/sql-reference.md) for the exact behavior.

| | Plain DuckDB server | PostgreSQL proxy | MDTPDB |
|---|---|---|---|
| Storage | DuckDB file | Upstream PostgreSQL | Parquet folders |
| Catalog | DuckDB internal | Upstream PostgreSQL | MDTPDB catalog + grants |
| Query engine | DuckDB | PostgreSQL | DuckDB per session |
| Data loading | SQL/files | Upstream | Arrow Flight `do_put` |
| Client protocol | Depending on server | PostgreSQL | PostgreSQL wire + Flight |
| Temporary tables | In the DuckDB file | Upstream session | Per-session DuckDB file |

## Architecture

```text
 SQL clients (psql, DBeaver, psycopg)
                  │ PostgreSQL wire :5432
                  ▼
      ┌───────────────────────────────┐
      │ MDTPDB PG frontend (riffq)    │
      │ auth, prepared statements,    │
      │ catalog DDL, system views     │
      └───────────────┬───────────────┘
                      │ Flight session
                      ▼
      ┌───────────────────────────────┐       ┌──────────────────┐
      │ Session process               │──────▶│ parquet folders  │
      │ DuckDB + SQL rewrite          │       │ (table data)     │
      │ temp tables, limits, cancel   │       └──────────────────┘
      └───────────────▲───────────────┘
                      │ catalog snapshot
      ┌───────────────┴───────────────┐
      │ Catalog: DuckDB metadata_db   │
      │ databases, schemas, tables,   │
      │ grants, default privileges    │
      └───────────────▲───────────────┘
                      │ do_put / health / cancel / compact
                      │ Arrow Flight :8815
             Data loaders and Flight clients
```

## Quick start

### Linux — Docker Hub

The published image includes the server and all dependencies:

```bash
docker pull cap83/mdtpdb:0.1.10

docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 \
  -p 127.0.0.1:9090:9090 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:0.1.10
```

Connect:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/main"
```

```sql
SELECT 42 AS answer;
```

A complete INSERT/SELECT example is in the
[Quick start guide](doc/quickstart.md).

### Windows — GitHub Release

Download the installers from
[GitHub Releases](https://github.com/cap83/mdtpdb/releases/tag/v0.1.10):

- [MDTPDB-Setup-0.1.10.exe](https://github.com/cap83/mdtpdb/releases/download/v0.1.10/MDTPDB-Setup-0.1.10.exe)
  — per-user installation, no administrator rights;
- [MDTPDB-AllUsers-Setup-0.1.10.exe](https://github.com/cap83/mdtpdb/releases/download/v0.1.10/MDTPDB-AllUsers-Setup-0.1.10.exe)
  — Program Files, ProgramData and the `MDTPDB` Windows service; requires UAC.

After installation the server listens on PostgreSQL `5432`, Flight `8815` and
metrics on `127.0.0.1:9090` (HTTP; HTTPS when TLS is configured). The all-users
installer can change the metrics port; metrics stay on loopback and are not
opened in Windows Firewall. The per-user installer uses the config default
`9090`; edit `config\server.yaml` if that port is busy.

### From source

Windows project virtual environment:

```powershell
.\.venv\Scripts\python.exe src\server.py
```

## Documentation

- [English documentation](doc/README.md)
- [Russian documentation](doc/ru/README.md)
- [Use cases (EN)](doc/use-cases.md) · [Сценарии использования (RU)](doc/ru/use-cases.md)
- [Quick start (EN)](doc/quickstart.md) · [Quick start (RU)](doc/ru/quickstart.md)
- [Data loading (EN)](doc/data-loading.md) — Flight, batches, parquet folders · [Загрузка данных (RU)](doc/ru/data-loading.md)
- [DuckDB database import (EN)](doc/import-duckdb.md) · [Импорт базы DuckDB (RU)](doc/ru/import-duckdb.md)
- [Roles (EN)](doc/roles.md) · [Роли (RU)](doc/ru/roles.md)
- [SQL regression tests](tests/integration_sql/README.md) — run against a fresh image
- [Function/operator coverage](tests/integration_sql/README.md#function-and-operator-coverage) — generated DuckDB catalog matrix
- [Administrator guide (EN)](doc/admin-guide.md) — deployment, backup, compaction, security · [Руководство администратора (RU)](doc/ru/admin-guide.md)
- [Examples](examples/README.md) — runnable scripts
- [User guide (EN)](doc/user-guide.md) · [User guide (RU)](doc/ru/user-guide.md)
- [Architecture (EN)](doc/arch.md) · [Architecture (RU)](doc/ru/arch.md)
- [SQL reference (EN)](doc/sql-reference.md) · [SQL reference (RU)](doc/ru/sql-reference.md)
- [Deploy on Linux (EN)](doc/deploy.md) · [Deploy on Linux (RU)](doc/ru/deploy.md)
- [Metrics (EN)](doc/metrics.md) · [Метрики (RU)](doc/ru/metrics.md)
- [S3 external tables (EN)](doc/s3.md) · [Внешние таблицы S3 (RU)](doc/ru/s3.md)
- [Backup manifest (EN)](doc/backup.md) · [Манифест бэкапа (RU)](doc/ru/backup.md)
- [Security review (EN)](doc/security.md) · [Обзор безопасности (RU)](doc/ru/security.md)
- [Windows build and installer](packaging/windows/README.md)
- [Changelog](CHANGELOG.md) · [История версий](doc/ru/CHANGELOG.md)
- [License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

## License

MDTPDB is licensed under the **Apache License 2.0**. See [LICENSE](LICENSE),
[NOTICE](NOTICE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

Originally started as "Made with Duct Tape and Prayers".
