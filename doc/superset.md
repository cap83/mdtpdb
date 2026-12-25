# Superset support

Type behavior for the new types: [Superset](clients/superset.md).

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
reflection. The optional package registers the `mdtpdb` SQLAlchemy dialect
(driver `psycopg2`) and a distinct `mdtpdb` Superset engine spec. Superset
therefore identifies the database as **MDTPDB**, not PostgreSQL. The dialect
uses the PostgreSQL 9.6 reflection path and reports empty constraint/index
metadata; the engine spec reuses Superset's PostgreSQL SQL generation and
time-grain helpers.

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
mdtpdb+psycopg2://admin:secret@127.0.0.1:55450/main
```

Superset's database backend and engine name are both `mdtpdb`; the installed
SQLAlchemy driver is `psycopg2`.

## Checked scope

The checked stack is MDTPDB 0.6.0, Apache Superset 6.1.0, SQLAlchemy 1.4.54,
psycopg2 2.9.13 and Python 3.10. The verified path covers:

- the MDTPDB engine spec (`engine=mdtpdb`, driver `psycopg2`);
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

Custom `mdp` types are reflected as `MDTPDBUserDefinedType`; extended scalar
arrays are `text[]`/`ARRAY(TEXT)`, while pguint and ENUM arrays keep their
custom array OIDs. Chart type inference for such user-defined columns remains
generic. See [Superset type behavior](clients/superset.md).

Superset 7 moves to SQLAlchemy 2.0; this package targets Superset 6.1 and
SQLAlchemy 1.4, so the engine spec needs a SQLAlchemy 2 port for 7.x.
