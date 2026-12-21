# Superset support

MDTPDB has an optional compatibility package,
[`mdtpdb-superset`](../packages/mdtpdb-superset/README.md), for Apache Superset
6.1.

Superset is a BI and SQL UI; it does not load data into MDTPDB. Bulk loading
continues to use Arrow Flight `do_put`.

## Why the package is needed

Superset 6.1 pins SQLAlchemy 1.4. The stock PostgreSQL dialect enables its
PostgreSQL 10+ catalog reflection when it sees the reported server version.
That reflection calls `pg_get_serial_sequence`, `json_build_object` and
`generate_subscripts` and casts through the `regclass` type. MDTPDB does not
implement these functions and types.

With the stock PostgreSQL dialect, Superset can connect and run SQL Lab
queries, but creating a table dataset fails during column/constraint
reflection. The optional package registers the `postgresql+mdtpdb` dialect:
Superset keeps its PostgreSQL engine spec, while SQLAlchemy uses the
PostgreSQL 9.6 reflection path and reports empty constraint/index metadata.

## Install

Install into the Superset Python environment:

```bash
pip install mdtpdb-superset
```

For the official Superset 6.1 Docker image, include `psycopg2` in the same
environment. A minimal image is:

```dockerfile
FROM apache/superset:6.1.0
USER root
RUN uv pip install --python /app/.venv/bin/python --no-cache \
    psycopg2-binary mdtpdb-superset
USER superset
```

MDTPDB 0.6.0 or newer is required for `pg_backend_pid()` support, which
Superset uses for query cancellation metadata.

## Connect

Use the SQLAlchemy URI:

```text
postgresql+mdtpdb://admin:secret@127.0.0.1:55450/main
```

The installed SQLAlchemy driver is `mdtpdb`; Superset's database backend
remains `postgresql`.

## Checked scope

The checked stack is MDTPDB 0.6.0, Apache Superset 6.1.0, SQLAlchemy 1.4.54,
psycopg2 2.9.13 and Python 3.10. The verified path covers:

- database connection test;
- schema and table listing;
- SQL Lab queries;
- table dataset creation with reflected columns and types;
- basic chart creation and chart data execution;
- `pg_backend_pid()` through the PostgreSQL wire protocol.

Only the column, table, schema and view surface is reflected. Primary keys,
foreign keys, indexes, unique constraints, check constraints and comments are
reported as empty because MDTPDB does not model or enforce them. Dashboard
layouts and Superset alerts/reports were not separately certified.

Superset 7 moves to SQLAlchemy 2.0; use the
[`mdtpdb-sqlalchemy`](../packages/mdtpdb-sqlalchemy/README.md) dialect there.
