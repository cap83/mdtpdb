# SQLAlchemy support

Type behavior for the new types: [SQLAlchemy](clients/sqlalchemy.md).

SQLAlchemy support is a tooling-compatibility layer for Python analytics. It
lets existing SQLAlchemy Core code connect to MDTPDB's PostgreSQL wire
frontend, reflect MDTPDB catalogs and run analytical SQL through a familiar
API. It is not a project to turn MDTPDB into a PostgreSQL OLTP replacement.

## Why this exists

- Python analytics, notebooks, data tools and internal services already use
  SQLAlchemy Core for connection management, expression construction and
  reflection.
- A dialect lets those tools work with MDTPDB without a custom database client.
- Arrow Flight remains the supported bulk-loading path. SQLAlchemy DML is for
  small edits and tool compatibility.

## Scope

Supported:

- `mdtpdb+psycopg://...` connections through SQLAlchemy's PostgreSQL `psycopg`
  dialect;
- reflection of schemas, tables, views and columns;
- parameterized `SELECT`;
- basic DDL;
- small `INSERT`, `UPDATE` and `DELETE` statements;
- multi-row `INSERT` through `executemany`.

Permanent DML is submitted with `WAIT`, so a SQLAlchemy call returns after the
queued mutation finishes. That is a completion boundary, not a transaction.

## Intentional non-goals

MDTPDB is an analytical database, so the SQLAlchemy support does not try to
provide:

- full SQLAlchemy ORM behavior (unit of work, identity map, generated keys);
- ACID transactions or rollback of permanent DML;
- `RETURNING`, sequences, identity columns or `SERIAL` autoincrement;
- enforced primary keys, foreign keys, indexes, unique/check constraints or
  comments;
- large-scale ingestion through SQL DML.

Analytical tables are usually loaded with explicit keys and through Arrow
Flight; an OLTP sequence or `RETURNING` contract is unnecessary for that
workflow. MDTPDB transactions are protocol-compatibility commands, not
isolation or rollback guarantees. Bulk DML rowcounts are not a reliable
contract.

## Reflection

Reflection reads MDTPDB's `information_schema`. Primary-key, foreign-key,
index, unique, check and comment metadata intentionally comes back empty.

MDTPDB stores the canonical catalog type. Some details that PostgreSQL clients
may expect are not preserved by that metadata:

- `REAL` may be reported as `DOUBLE PRECISION`;
- `TIMESTAMPTZ` columns may be reported as `TIMESTAMP`, while values on the
  wire can still be timezone-aware;
- `INTEGER[]` columns can be cataloged as `TEXT`, while query results can still
  arrive as lists;
- numeric precision/scale, `VARCHAR` length and `BIT` length are not reflected.

These are MDTPDB metadata limitations; the dialect does not invent information
that the catalog does not contain.

## Checked type set

The checked path uses SQLAlchemy 2.1.10 and psycopg 3.3.9. The integration test
creates a managed table and verifies both reflected types and Python values.
The table below is the checked built-in set, not an exhaustive list of MDTPDB
types; the current wire mapping is in [type compatibility](type-compatibility.md).
Custom `mdp` types are reflected as `MDTPDBUserDefinedType`; arrays of extended
scalar types are reflected as `ARRAY(TEXT)`. See
[SQLAlchemy type behavior](clients/sqlalchemy.md) for the complete matrix and
special cases.

| Declared type | Reflected SQLAlchemy type | Python value | Note |
|---|---|---|---|
| `BOOLEAN` | `BOOLEAN` | `bool` | |
| `SMALLINT`, `INTEGER`, `BIGINT` | corresponding integer type | `int` | |
| `REAL` | `DOUBLE PRECISION` | `float` | catalog reports `float8` |
| `DOUBLE` | `DOUBLE PRECISION` | `float` | |
| `DECIMAL(18,4)` | `NUMERIC` | `Decimal` | precision/scale not reflected |
| `VARCHAR` | `VARCHAR` | `str` | length not reflected |
| `DATE` | `DATE` | `date` | |
| `TIME` | `TIME` | `time` | |
| `TIMESTAMP` | `TIMESTAMP` | `datetime` | |
| `TIMESTAMPTZ` | `TIMESTAMP` | timezone-aware `datetime` in UTC | timezone not in reflected type |
| `INTERVAL` | `INTERVAL` | `timedelta` | |
| `UUID` | `UUID` | `uuid.UUID` | |
| `JSON` | `JSON` | `dict` | |
| `INTEGER[]` | `TEXT` | `list[str]` | cataloged as `TEXT`; query result is a list |
| `BIT` | `BIT` | bit string | length not reflected |
| `BLOB` | `BYTEA` | `bytes` | |

Direct array expressions preserve list values on the wire, including `NULL`
elements (`[1, NULL, 3]` arrives as `["1", None, "3"]`). JSON, UUID, decimal and
temporal values arrive as their Python equivalents.

The executable check is
[`test_sqlalchemy_extended_type_reflection`](../tests/integration_sql/test_sqlalchemy.py).

## Transactions and DML

MDTPDB accepts `BEGIN`, `COMMIT`, `ROLLBACK`, `SAVEPOINT`, `ROLLBACK TO` and
`RELEASE` for PostgreSQL protocol compatibility. These commands do not provide
ACID isolation, and rolling back a savepoint or transaction does not undo
permanent MDTPDB DML.

`WAIT` makes a DML call wait for its queued mutation to finish; it does not make
the surrounding transaction atomic. For large or transactional loading, use
Arrow Flight and the documented loader workflow instead of SQL DML.

## Packages and tests

Installation and usage are documented in the
[`mdtpdb-sqlalchemy` README](../packages/mdtpdb-sqlalchemy/README.md). The
integration tests are in
[`tests/integration_sql/test_sqlalchemy.py`](../tests/integration_sql/test_sqlalchemy.py)
and the package-level checks are in
[`packages/mdtpdb-sqlalchemy/tests`](../packages/mdtpdb-sqlalchemy/tests).
