# MDTPDB

**Metadata-Driven Tabular Platform, DuckDB Backend** — a platform for analytical
tabular data: a PostgreSQL-wire and Arrow Flight server with parquet storage,
a metadata catalog and a DuckDB query engine. The catalog defines which tables
exist, where their data lives and who may access them; SQL is rewritten from
that catalog before execution.

Version: **0.0.2**.

> [!WARNING]
> **Early-stage project.** MDTPDB is under active development and is **not
> recommended for production use**. APIs, the catalog schema, SQL behavior and
> on-disk formats may change without notice, and no stability or security
> guarantees are provided yet.

## Documentation

- [English documentation](doc/README.md)
- [Russian documentation](doc/ru/README.md)
- [Quick start (EN)](doc/quickstart.md) · [Quick start (RU)](doc/ru/quickstart.md)
- [User guide (EN)](doc/user-guide.md) · [User guide (RU)](doc/ru/user-guide.md)
- [Architecture (EN)](doc/arch.md) · [Architecture (RU)](doc/ru/arch.md)
- [SQL reference (EN)](doc/sql-reference.md) · [SQL reference (RU)](doc/ru/sql-reference.md)
- [Deploy on Linux (EN)](doc/deploy.md) · [Deploy on Linux (RU)](doc/ru/deploy.md)
- [Windows build and installer](packaging/windows/README.md)

## Quick start

Windows, project virtual environment:

```powershell
.\.venv\Scripts\python.exe src\server.py
```

The server listens on PostgreSQL (`5432`) and Arrow Flight (`8815`). The
metadata catalog lives in `data/system.db`; data is stored as folders of parquet
files. See the user guide for catalog commands, data loading, permissions and
sessions.

---

Originally started as "Made with Duct Tape and Prayers".
