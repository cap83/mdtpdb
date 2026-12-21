# mdtpdb-superset

SQLAlchemy 1.4 compatibility dialect for connecting Apache Superset 6.1 to
MDTPDB.

Superset 6.1 pins SQLAlchemy 1.4. The stock PostgreSQL dialect sends
PostgreSQL 10+ metadata reflection SQL that uses `pg_get_serial_sequence`,
`json_build_object`, `generate_subscripts` and the `regclass` type. MDTPDB
does not implement these functions and types. Without this dialect, Superset
can run SQL Lab queries but cannot create a table dataset.

The package registers the `postgresql+mdtpdb` SQLAlchemy dialect. Superset
continues to use its PostgreSQL engine spec, while SQLAlchemy uses the
PostgreSQL 9.6 reflection path and reports empty constraint/index metadata.

## Install

Install into the Superset environment (for the official Superset 6.1 Docker
image, that is `/app/.venv`):

```bash
pip install mdtpdb-superset
```

## Connect

Add a Superset database with this SQLAlchemy URI:

```text
postgresql+mdtpdb://admin:secret@127.0.0.1:55450/main
```

The installed driver is `mdtpdb`; the Superset backend remains `postgresql`.
For the official Superset Docker image, make sure `psycopg2` is available in
the image (for example, install `psycopg2-binary` in the same environment).

## Scope

Checked with Apache Superset 6.1.0, SQLAlchemy 1.4.54 and psycopg2 2.9:

- database connection test;
- schema and table listing;
- SQL Lab queries;
- column reflection and table dataset creation;
- basic chart creation.

Reflection is intentionally limited to MDTPDB catalog capabilities:

- schemas, tables, views and columns;
- primary keys, foreign keys, indexes, unique constraints, check constraints
  and comments are reported as empty/absent.

MDTPDB does not enforce these objects, so the dialect does not invent them.
Superset 7.x moves to SQLAlchemy 2.0; use the `mdtpdb-sqlalchemy` package there.
