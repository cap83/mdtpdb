# mdtpdb-superset

Type behavior for the new types: [Superset](../../doc/clients/superset.md).

SQLAlchemy 1.4 dialect and Apache Superset 6.1 engine spec for MDTPDB.

Superset 6.1 pins SQLAlchemy 1.4. The stock PostgreSQL dialect sends
PostgreSQL 10+ metadata reflection SQL that uses `pg_get_serial_sequence`,
`json_build_object`, `generate_subscripts` and the `regclass` type. MDTPDB
does not implement these functions and types. Without this package, Superset
can run SQL Lab queries but cannot create a table dataset.

The package registers two extension points:

- SQLAlchemy dialect `mdtpdb` (backend) with the `psycopg2` driver;
- Superset DB engine spec `mdtpdb`, named **MDTPDB** in the UI.

The dialect uses the PostgreSQL 9.6 reflection path and reports empty
constraint/index metadata, matching MDTPDB's catalog capabilities. The engine
spec reuses Superset's PostgreSQL SQL generation and time-grain helpers.

## Install

Install into the Superset environment (for the official Superset 6.1 Docker
image, that is `/app/.venv`):

```bash
pip install mdtpdb-superset
```

## Connect

Add a Superset database with this SQLAlchemy URI:

```text
mdtpdb+psycopg2://admin:secret@127.0.0.1:55450/main
```

Superset shows `MDTPDB` as the database engine and `psycopg2` as the driver.
For the official Superset Docker image, make sure `psycopg2` is available in
the image (for example, install `psycopg2-binary` in the same environment).

## Scope

Checked with Apache Superset 6.1.0, SQLAlchemy 1.4.54 and psycopg2 2.9:

- database connection test;
- schema and table listing;
- SQL Lab queries;
- column reflection and table dataset creation;
- basic chart creation and chart data execution.

Reflection is intentionally limited to MDTPDB catalog capabilities:

- schemas, tables, views and columns;
- primary keys, foreign keys, indexes, unique constraints, check constraints
  and comments are reported as empty/absent.

MDTPDB does not enforce these objects, so the dialect does not invent them.
Superset 7.x moves to SQLAlchemy 2.0; this package targets Superset 6.1 and
SQLAlchemy 1.4, so a SQLAlchemy 2 port of the engine spec is required for 7.x.
