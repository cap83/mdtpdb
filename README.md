# MaDeToProcess.db

<img src="assets/mascot-3.1.webp" alt="MaDeToProcess.db mascot" width="420" align="right">

**MaDeToProcess.db is an OLAP DBMS powered by the DuckDB engine with managed
Parquet storage.**

It is built for fast analytical SQL. DuckDB executes queries over columnar
data; MaDeToProcess.db provides the database layer around it: a durable
catalog, multiple databases and schemas, users and privileges, per-session
engines, managed Parquet table storage, and data ingestion over Arrow Flight.
For tooling compatibility, MaDeToProcess.db mimics the PostgreSQL wire protocol
and exposes its own SQL dialect layered over DuckDB SQL.

[![GitHub release](https://img.shields.io/github/v/release/cap83/mdtpdb)](https://github.com/cap83/mdtpdb/releases/latest)
[![Docker pulls](https://img.shields.io/docker/pulls/cap83/mdtpdb)](https://hub.docker.com/r/cap83/mdtpdb)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

Version: **0.6.0** — beta until 1.0. Versioning is
`MAJOR.MINOR.PATCH`: major = large/breaking changes, minor = new functionality,
patch = partially implemented functionality or bug fixes
([details](doc/versioning.md)).

> [!NOTE]
> **MaDeToProcess.db is in beta, but the core analytical functionality is already
> implemented. Feel free to try it!**
>
> PostgreSQL wire access, Arrow Flight ingestion, managed Parquet storage,
> catalog and permissions, and SQL execution are usable. MaDeToProcess.db is not a
> drop-in PostgreSQL replacement, and some features remain limited; APIs, the
> catalog schema, SQL behavior and on-disk formats may still change before 1.0.
>
> Feedback, bug reports and compatibility findings are welcome:
> <https://github.com/cap83/mdtpdb/issues>.
>
> **Name note.** `MaDeToProcess.db` is the product name. `MDTPDB` is short for
> `MaDeToProcess.db`; the shorter forms `mdtpdb` and `mdtp` are used below. The
> repository, Python packages, Docker image, `MDTPDB_*` environment variables
> and installer names retain the `mdtpdb` identifier.

## Keywords

OLAP DBMS · analytical database · DuckDB engine · managed Parquet storage ·
PostgreSQL wire compatibility · Arrow Flight ingestion · catalog-aware SQL
dialect

## Product overview

### Fast OLAP on DuckDB

DuckDB is the execution engine. Its vectorized, columnar engine handles scans,
filters, joins, aggregations and analytical SQL; each session runs in its own
DuckDB process with temporary tables, limits and cancellation. The query path
is therefore DuckDB's analytical engine over columnar Parquet data, not a
row-oriented PostgreSQL execution path.

### Managed Parquet storage

Table data lives in folders of Parquet files, not in a single embedded DuckDB
file. The catalog tracks databases, schemas, tables, views, grants and managed
file manifests; compaction, retention and session lifecycle policies work on top
of that metadata. This keeps storage inspectable and portable while the engine
still sees columnar data.

### PostgreSQL mimicry for tooling compatibility

mdtpdb mimics PostgreSQL at the wire level so existing tools can connect:
`psql`, DBeaver, BI clients and PostgreSQL drivers use their normal connection
flow. The project emulates the PostgreSQL catalog to improve compatibility.

### SQL dialect

DDL follows DuckDB SQL. DML is extended with mdtpdb's own partition-aware and
async semantics. The permission model and commands mirror PostgreSQL: roles,
`GRANT`/`REVOKE`, ownership and default privileges.

### Arrow Flight ingestion

Bulk data enters through the Arrow Flight API. The server writes Parquet and
updates the catalog, with append/overwrite modes, batching and compression
options. DML is available for smaller changes; Flight is the main loading path.

### Data-loading integrations

Dedicated clients are available for Python, Apache Airflow, Apache Spark and
Kafka Connect. All load through the Arrow Flight API.

### Catalog, isolation and access control

mdtpdb runs multiple databases and schemas over one managed data root.
Users, roles, grants, default privileges, session lifecycle and per-session
engine isolation sit above the storage and execution layers. DuckDB remains the
query engine; mdtpdb is the database, catalog and storage layer around it.

## Built on existing components

The project deliberately reuses mature components instead of reimplementing
low-level infrastructure:

- **riffq** — PostgreSQL wire protocol, prepared statements and catalog
  emulation;
- **DuckDB** — query execution and local session databases;
- **pyarrow / parquet** — Arrow data interchange and columnar storage;
- **sqlglot** — SQL parsing, validation and rewriting;
- **ZeroMQ (pyzmq)** — inter-process transport for session and metadata-service
  messages;
- **Python 3.12** — the orchestration, session protocol and catalog logic.

As a result, almost all project code is high-level Python and stays small
enough to audit and extend. The performance-critical work — protocol handling,
DuckDB execution and Arrow/Parquet IO — happens inside the native libraries.
The trade-off is that deep protocol or planner changes require changes in
riffq or DuckDB rather than in mdtpdb itself.

The compact Python control plane also makes the project practical to work on
with AI coding assistants, and external AI clients can use mdtpdb through
standard SQL and Arrow Flight interfaces.

## Quick start

The published Docker image includes the server and all dependencies:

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

For Windows installers, deployment and other setup details, see the
documentation below.

## Documentation

- [Quick start](doc/quickstart.md)
- [Tool compatibility](doc/tool-compatibility.md)
- [Use cases](doc/use-cases.md)
- [Data loading](doc/data-loading.md)
- [User guide](doc/user-guide.md)
- [Administrator guide](doc/admin-guide.md)
- [Architecture](doc/arch.md)
- [Partitioning](doc/partitioning.md)
- [SQL reference](doc/sql-reference.md)
- [Type system contract](doc/type-system.md)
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

mdtpdb is licensed under the **Apache License 2.0**. See [LICENSE](LICENSE),
[NOTICE](NOTICE), [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and the full
third-party license texts in [`licenses/`](licenses/).

---

Originally started as "Made with Duct Tape and Prayers".
