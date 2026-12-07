# MDTPDB documentation

**Metadata-Driven Tabular Platform, DuckDB Backend.**

- [Use cases](use-cases.md) — analysts, S3 parquet, BI marts for Superset;
- [Quick start](quickstart.md) — start, connect, INSERT/SELECT, make a table permanent;
- [Data loading](data-loading.md) — Flight ingestion, batches, parquet folders ([RU](ru/data-loading.md));
- [DuckDB database import](import-duckdb.md) — import a `.duckdb` file into a new database ([RU](ru/import-duckdb.md));
- [Roles](roles.md) — PostgreSQL-style role membership and inherited privileges ([RU](ru/roles.md));
- [SQL regression tests](../tests/integration_sql/README.md) — end-to-end scenarios on a fresh image;
- [Function/operator coverage](../tests/integration_sql/README.md#function-and-operator-coverage) — generated DuckDB catalog coverage;
- [User guide](user-guide.md) — connection, SQL, catalog, data loading, permissions, sessions;
- [Administrator guide](admin-guide.md) — deployment, users, limits, backup, TLS, compaction, upgrades ([RU](ru/admin-guide.md));
- [Architecture](arch.md) — catalog, sessions, rewriting, storage, roadmap;
- [SQL reference](sql-reference.md) — supported statements, types and functions;
- [DuckDB functions appendix](functions-appendix.md) — generated function list;
- [Benchmark](benchmark.md) — load and query measurements;
- [Deploy on Linux](deploy.md) — Docker build, tests, compose, troubleshooting.
- [Metrics](metrics.md) — Prometheus endpoint and metric names.
- [S3 external tables](s3.md) — read-only parquet prefixes in S3/MinIO.
- [Backup manifest](backup.md) — files to copy for a file-level backup.
- [Security review](security.md) — findings, TLS and deployment checklist.
- [Examples](../examples/README.md) — runnable loading, query, compaction and admin scripts.
- [Changelog](../CHANGELOG.md) — release notes for every version.
- [License](../LICENSE) — Apache License 2.0; see also [third-party notices](../THIRD_PARTY_NOTICES.md).
- [Russian documentation](ru/README.md)

0.1.10 is the current stable release. See the [changelog](../CHANGELOG.md) for compatibility notes.
