# mdtpdb-sqlalchemy

Type behavior for the new types: [SQLAlchemy](../../doc/clients/sqlalchemy.md).

SQLAlchemy dialect for MDTPDB, built on SQLAlchemy's PostgreSQL `psycopg`
dialect and the PostgreSQL wire protocol served by MDTPDB.

## Install

```bash
pip install mdtpdb-sqlalchemy
```

## Connect

```python
from sqlalchemy import create_engine, text

engine = create_engine(
    "mdtpdb+psycopg://admin:secret@127.0.0.1:55450/main"
)
with engine.connect() as conn:
    print(conn.execute(text("select 1")).scalar())
```

## Scope

The dialect connects through the PostgreSQL protocol and exposes MDTPDB
metadata through SQLAlchemy reflection:

- schemas;
- tables and views;
- columns and PostgreSQL-like SQLAlchemy types;
- empty primary-key, foreign-key, index, unique, check and comment metadata.

MDTPDB does not enforce primary keys, foreign keys, indexes or check
constraints in its catalog. Reflection therefore reports no such objects;
it does not invent them.

The checked path uses SQLAlchemy 2.1.10 and psycopg 3:

- parameterized `SELECT` statements use the PostgreSQL extended protocol;
- permanent `INSERT`, `UPDATE` and `DELETE` are compiled with `WAIT`, so the
  statement returns after the queued mutation finishes;
- multi-row inserts use `executemany`;
- `RETURNING` is not generated because MDTPDB does not support it.

Reflection reads `information_schema` for columns, tables and views.
SQLAlchemy's built-in PostgreSQL reflection queries that depend on
`generate_subscripts`, `to_regtype`, PostgreSQL escape clauses and other
functions not implemented by MDTPDB are not used. DDL suppresses PostgreSQL
`SERIAL`/`BIGSERIAL`/`SMALLSERIAL` types; MDTPDB does not auto-generate
primary-key values.

## Transactions

MDTPDB accepts PostgreSQL transaction and savepoint commands (`BEGIN`,
`COMMIT`, `ROLLBACK`, `SAVEPOINT`, `ROLLBACK TO`, `RELEASE`) as protocol
compatibility commands. They do not provide ACID isolation across MDTPDB
tables. Do not rely on SQLAlchemy transactions for rollback of permanent
MDTPDB DML.

## Limitations

This is an initial dialect for tool compatibility. It is scoped to
SQLAlchemy Core and does not claim complete SQLAlchemy ORM behavior. Bulk
DML rowcounts are not reliable. Check the repository ROADMAP for the current
certification scope.
