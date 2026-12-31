# ModiTopDB

<img src="assets/mascot-3.1.webp" alt="ModiTopDB mascot" width="420" align="right">

**ModiTopDB is an OLAP DBMS powered by the DuckDB engine with
managed Parquet storage.**

It is built for fast analytical SQL over billion-row tables. Columnar storage
keeps scans, filters, joins and aggregations fast and interactive. ModiTopDB is
designed for dashboards, ad-hoc analysis, reporting and data-processing
workloads.

[![GitHub release](https://img.shields.io/github/v/release/cap83/mdtpdb)](https://github.com/cap83/mdtpdb/releases/latest)
[![Docker pulls](https://img.shields.io/docker/pulls/cap83/mdtpdb)](https://hub.docker.com/r/cap83/mdtpdb)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

ModiTopDB is beta until 1.0. Versioning is
`MAJOR.MINOR.PATCH`: major = large/breaking changes, minor = new functionality,
patch = partially implemented functionality or bug fixes
([details](doc/versioning.md)).

> [!NOTE]
> **All functionality is implemented. ModiTopDB is now in final review,
> testing and documentation cleanup before 1.0. Feel free to try it!**
>
> PostgreSQL wire access, Arrow Flight SQL, Arrow Flight ingestion, managed
> Parquet storage, catalog and permissions, profiling, replication and SQL
> execution are implemented and usable. ModiTopDB is not a drop-in PostgreSQL
> replacement.
>
> Beta status remains until the final review is complete. Feedback, bug reports
> and compatibility findings are welcome:
> <https://github.com/cap83/mdtpdb/issues>.
>
> **Name note.** `ModiTopDB` is the product name; in prose it may be shortened
> to `MDTP`, `mdtpdb` or `mdtp`. The repository, Python packages, Docker image,
> `MDTPDB_*` environment variables and installer names retain the `mdtpdb`
> identifier.

## Keywords

OLAP DBMS · analytical database · DuckDB engine · managed Parquet storage ·
PostgreSQL wire compatibility · Arrow Flight SQL · Arrow Flight ingestion ·
catalog-aware SQL dialect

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

MDTP mimics PostgreSQL at the wire level so existing tools can connect:
`psql`, DBeaver, BI clients and PostgreSQL drivers use their normal connection
flow. The project emulates the PostgreSQL catalog to improve compatibility.
See the [verified compatibility list](doc/tool-compatibility.md).

PostgreSQL wire is the compatibility path for existing tools. For native
columnar access, the preferred SQL interface is Arrow Flight SQL.

### SQL dialect

SELECT queries follow DuckDB SQL. DML is extended with MDTP's own partition-aware
and async semantics. The permission model and commands mirror PostgreSQL: roles,
`GRANT`/`REVOKE`, ownership and default privileges.

### Type system

All built-in DuckDB 2.0.1 types are covered, including `HUGEINT`, `UHUGEINT`,
`BIGNUM`/`VARINT`, `TIME_NS`, `TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`/
`TIMESTAMP_NS`/`TIMESTAMPTZ_NS`, `INTERVAL`, `BIT`, `UNION`, `GEOMETRY`, `VARIANT`, arrays,
`STRUCT`, `MAP` and named `ENUM`. The contract is in
[the type system document](doc/type-system.md); PostgreSQL/Arrow wire details
are in [type compatibility](doc/type-compatibility.md).

### Arrow Flight and Flight SQL

The Arrow Flight endpoint is the primary programmatic interface. It supports
standard **Arrow Flight SQL** as a first-class SQL interface, alongside the
MDTP arrow-native ingestion/query API and a typed protobuf control API
(`mdtpdb.flight`: system views, session resources, users/roles/settings and
admin commands).

Flight SQL is the preferred SQL path for columnar workloads. It was designed
specifically for columnar databases: queries, metadata and bulk data travel as
Arrow columnar batches, matching DuckDB and Parquet without row-oriented
serialization overhead.

The Flight SQL surface covers SQL query/update, catalog metadata, SQL info,
prepared statements, temporary tables, bulk ingest and HTTP Basic/Bearer
session authentication. `mdp.*` system views are queryable through Flight SQL
and appear in Flight SQL metadata discovery for DBeaver. The legacy raw-SQL and
JSON actions remain on the same listener.

Bulk data enters through Flight and writes Parquet with append/overwrite modes,
batching and compression options. DML is available for smaller changes.

### Data-loading integrations

Dedicated clients are available for Python, Apache Airflow, Apache Spark and
Kafka Connect. All load through the Arrow Flight API.

### Catalog, isolation and access control

MDTP runs multiple databases and schemas over one managed data root.
Users, roles, grants, default privileges, session lifecycle and per-session
engine isolation sit above the storage and execution layers. DuckDB remains the
query engine; MDTP is the database, catalog and storage layer around it.

## Built on existing components

The project deliberately reuses mature components instead of reimplementing
low-level infrastructure:

- **riffq** — PostgreSQL wire protocol, prepared statements and catalog
  emulation;
- **DuckDB** — query execution and local session databases;
- **pyarrow / parquet** — Arrow data interchange and columnar storage;
- **protobuf** — typed Arrow Flight SQL protocol messages;
- **sqlglot** — SQL parsing, validation and rewriting;
- **ZeroMQ (pyzmq)** — inter-process transport for session and metadata-service
  messages;
- **Python 3.12** — the orchestration, session protocol and catalog logic.

As a result, almost all project code is high-level Python and stays small
enough to audit and extend. The performance-critical work — protocol handling,
DuckDB execution and Arrow/Parquet IO — happens inside the native libraries.
The trade-off is that deep protocol or planner changes require changes in
riffq or DuckDB rather than in MDTP itself.

The compact Python control plane also makes the project practical to work on
with AI coding assistants, and external AI clients can use MDTP through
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
- [Client type behavior](doc/clients/README.md)
- [Deployment](doc/deployment.md)
- [Building from source](doc/building-from-source.md)
- [Metrics](doc/metrics.md)
- [S3 external tables](doc/s3.md)
- [Backup manifest](doc/backup.md)
- [Catalog replication and read-only replicas](doc/replication.md)
- [High availability runbook](doc/ha.md)
- [Storage compatibility and durability contract (Russian)](doc/ru/storage-compatibility-contract.md)
- [Changelog](CHANGELOG.md)
- [License](LICENSE)
- [Third-party notices](THIRD_PARTY_NOTICES.md)
- [FAQ](doc/faq.md)
- [Benchmark](doc/benchmark.md)
- [Russian documentation](doc/ru/README.md)

## License

ModiTopDB is licensed under the **Apache License 2.0**. See [LICENSE](LICENSE),
[NOTICE](NOTICE), [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and the full
third-party license texts in [`licenses/`](licenses/).

---

Originally started as "Made with Duct Tape and Prayers".
