# mdtpdb

Metadata-Driven Transaction Processing Database: a PostgreSQL-wire + Arrow Flight
server on a DuckDB catalog with parquet storage.

> [!WARNING]
> **Early-stage project.** MDTPDB is under active development and is **not
> recommended for production use**. APIs, the catalog schema, SQL behavior and
> on-disk formats may change without notice, and no stability or security
> guarantees are provided yet.

- [User guide — русский / English](doc/user-guide.md)
- [Architecture and roadmap](doc/arch.md)
- [Supported types and functions (SQL reference)](doc/sql-reference.md)
- [Full DuckDB function list](doc/functions-appendix.md)
- [Benchmark: load and queries](doc/benchmark.md)
- [Deploy on Linux (Docker)](doc/deploy.md)
- [Windows build and installer](packaging/windows/README.md)

Quick start (Windows, project venv):

```powershell
.\.venv\Scripts\python.exe src\server.py
```

The server listens on PostgreSQL (`5432`) and Arrow Flight (`8815`). The metadata
catalog lives in `data/system.db`; data is stored as folders of parquet files.
See the user guide for catalog commands, data loading, permissions and
compaction.

---

Originally started as "Made with Duct Tape and Prayers".
