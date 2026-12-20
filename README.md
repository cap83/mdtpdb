# MDTPDB

<img src="assets/mascot-3.1.webp" alt="MDTPDB mascot" width="420" align="right">

**Metadata-Driven Tabular Platform, DuckDB Backend** — an analytical database
that speaks PostgreSQL on the client side, ingests data over Arrow Flight and
stores table data as parquet. A DuckDB catalog defines tables, file locations
and privileges; SQL is rewritten from that catalog before it reaches the
per-session DuckDB engine.

**AI-friendly.** MDTPDB is an AI-friendly analytical database: a developer
with an AI coding assistant can add a typical feature in a couple of hours.
The control plane is written in Python and kept compact, modular and testable,
so work on catalog rules, SQL dispatch, sessions, storage orchestration and
similar functionality does not require a long native-code build cycle. Both
AI coding assistants and external AI clients can work with MDTPDB through
standard SQL and Arrow Flight interfaces.

[![GitHub release](https://img.shields.io/github/v/release/cap83/mdtpdb)](https://github.com/cap83/mdtpdb/releases/latest)
[![Docker pulls](https://img.shields.io/docker/pulls/cap83/mdtpdb)](https://hub.docker.com/r/cap83/mdtpdb)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

Version: **0.5.1** — stable release series. Versioning is
`MAJOR.MINOR.PATCH`: major = large/breaking changes, minor = new functionality,
patch = partially implemented functionality or bug fixes
([details](doc/versioning.md)).

> [!WARNING]
> **Early-stage project.** MDTPDB is under active development and is **not
> recommended for production use**. APIs, the catalog schema, SQL behavior and
> on-disk formats may change without notice, and no stability or security
> guarantees are provided yet.
>
> Feedback from enthusiasts is welcome: ideas, bug reports, compatibility
> findings, benchmarks, use cases and documentation fixes are all valuable.
> Open an issue at <https://github.com/cap83/mdtpdb/issues>.

> [!NOTE]
> **Tested clients.** `psql` and JDBC/pgJDBC are mandatory parts of the
> project's test matrix; `psycopg` is also used for protocol tests. DBeaver is
> the only tested GUI/SQL UI. Other GUI tools (DataGrip, Navicat, HeidiSQL,
> TablePlus, BI SQL consoles, etc.) are not tested; they may work, but
> compatibility is not guaranteed.
>
> **Power BI DirectQuery (basic compatibility).** The built-in PostgreSQL
> connector has been smoke-tested in DirectQuery mode: connection setup and
> Npgsql type discovery, loading tables, basic aggregations and filters, and
> date extraction (`YEAR` → PostgreSQL `extract`). This is a basic
> compatibility check, not a full DirectQuery conformance claim.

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
  parquet-backed database with `mdp_import_duckdb(...)`;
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
docker pull cap83/mdtpdb:latest

docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 \
  -p 127.0.0.1:9090:9090 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0 \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest
```

Connect:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/main"
```

The bootstrap user provisioned by `MDTPDB_USER` is always a superuser. Create
additional, unprivileged users with `CREATE USER` and grant them only the
privileges they need.

The default database is `main`; there is no automatically created `postgres`
database. In DBeaver, set the connection database to `main`. If
`MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE` is left enabled, the bootstrap user
can still open a SQL editor and run
`ALTER USER current_user WITH PASSWORD '...'`; data queries are blocked until
that succeeds.

```sql
SELECT 42 AS answer;
```

A complete INSERT/SELECT example is in the
[Quick start guide](doc/quickstart.md).

### Windows — GitHub Release

> **0.5.1 Windows installers are signed with a self-signed code-signing
> certificate.** Windows shows an "Unknown publisher" warning until the public
> certificate is trusted. Verify the published SHA-256 checksums before running.
> The certificate is published as `MDTPDB-SelfSigned-CodeSigning.cer`.

Download the installers from
[GitHub Releases](https://github.com/cap83/mdtpdb/releases/tag/v0.5.1):

- [MDTPDB-Setup-0.5.1.exe](https://github.com/cap83/mdtpdb/releases/download/v0.5.1/MDTPDB-Setup-0.5.1.exe)
  — per-user installation, no administrator rights;
- [MDTPDB-AllUsers-Setup-0.5.1.exe](https://github.com/cap83/mdtpdb/releases/download/v0.5.1/MDTPDB-AllUsers-Setup-0.5.1.exe)
  — Program Files, ProgramData and the `MDTPDB` Windows service; requires UAC.

The self-signed signing certificate is
[MDTPDB-SelfSigned-CodeSigning.cer](https://github.com/cap83/mdtpdb/releases/download/v0.5.1/MDTPDB-SelfSigned-CodeSigning.cer). To trust it on a target
machine, import it into `Trusted Root Certification Authorities` and
`Trusted Publishers` for the current user, then verify the installer signature.
A self-signed certificate proves the file was signed by the holder of that
certificate; it does not replace a publicly trusted CA certificate.

After installation the server listens on PostgreSQL `5432`, Flight `8815` and
metrics on `127.0.0.1:9090` (HTTP; HTTPS when TLS is configured). The all-users
installer can change the metrics port; metrics stay on loopback and are not
opened in Windows Firewall. The per-user installer uses the config default
`9090`; edit `config\server.yaml` if that port is busy.

### From source

Windows project virtual environment:

```powershell
.\.venv\Scripts\python.exe -m mdtpdb.server
```

## Demo database

For demos, tutorials and tooling experiments, the repository includes the
RoastDuckStore synthetic online-store database. It has a staging layer, a
Kimball star schema in `dwh`, analytical views and an optional web dataset,
and loads with one command:

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\load_demo.py --reset --with-web-events
```

See [the demo guide](examples/roastduckstore/README.md) for connection options,
the Kimball schema, CSV stage→transform→dedup→partition-swap scenario,
analytics/retention scripts and sample queries.
A Russian guide is available at
[README.ru.md](examples/roastduckstore/README.ru.md).

## Python client

The lightweight Arrow Flight client is distributed separately as
`mdtpdb-client`. It depends on `pyarrow` and does not require the server
runtime (`duckdb`, riffq, pandas):

```bash
pip install mdtpdb-client
# pandas support for MdtpFlightClient.execute()
pip install "mdtpdb-client[pandas]"
```

```python
from mdtpdb_client import MdtpFlightClient

with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
    client.login(user="admin", password="secret", database="demo")
    print(client.query("select 42 as answer"))
```

Uploads can use `put(..., compression="lz4")` or `"zstd"` to compress Arrow
record batches on the Flight wire. Query results are still sent uncompressed by
the server.

See the [client package README](packages/mdtpdb-client/README.md). The legacy
import `mdtpdb.protocols.flight_client` remains as a compatibility shim.

## Tool compatibility (Совместимость инструментов)

Compatibility checks are collected in
[Tool compatibility](doc/tool-compatibility.md)
([Russian](doc/ru/tool-compatibility.md)). The current matrix covers:

- SQL clients: `psql`, JDBC/pgJDBC and `psycopg`;
- SQLAlchemy Core through the optional `mdtpdb-sqlalchemy` dialect;
- DBeaver as the tested GUI/SQL UI;
- the Power BI Desktop built-in PostgreSQL connector in DirectQuery mode;
- a manual Power BI DAX function set run against Power BI Desktop's local
  Analysis Services instance.

The current Power BI Desktop checks were run with Power BI Desktop 2.161.851.0
(26.12).

The Power BI section includes the checked DAX function list and links to the
current report:
[Power BI DAX coverage](doc/powerbi-dax-coverage.md) /
[Проверенные DAX-функции](doc/ru/powerbi-dax-coverage.md).

## Documentation

- [Quick start](doc/quickstart.md)
- [Tool compatibility](doc/tool-compatibility.md)
- [Power BI DAX coverage](doc/powerbi-dax-coverage.md)
- [Use cases](doc/use-cases.md)
- [Data loading](doc/data-loading.md)
- [User guide](doc/user-guide.md)
- [Administrator guide](doc/admin-guide.md)
- [Architecture](doc/arch.md)
- [Partitioning](doc/partitioning.md)
- [SQL reference](doc/sql-reference.md)
- [Type compatibility](doc/type-compatibility.md)
- [Benchmark](doc/benchmark.md)
- [Deployment](doc/deployment.md)
- [Building from source](doc/building-from-source.md)
- [Metrics](doc/metrics.md)
- [S3 external tables](doc/s3.md)
- [Backup manifest](doc/backup.md)
- [Changelog](CHANGELOG.md)
- [License](LICENSE)
- [Third-party notices](THIRD_PARTY_NOTICES.md)
- [Russian documentation](doc/ru/README.md)

## License

MDTPDB is licensed under the **Apache License 2.0**. See [LICENSE](LICENSE),
[NOTICE](NOTICE), [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and the full
third-party license texts in [`licenses/`](licenses/).

---

Originally started as "Made with Duct Tape and Prayers".
