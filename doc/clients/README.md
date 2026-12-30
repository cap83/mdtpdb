# Client type behavior

This section documents how each MDTPDB client handles the DuckDB 2.0.1
extended types: `HUGEINT`, `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`, `TIMETZ`,
`TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS`/`TIMESTAMPTZ_NS`, `INTERVAL`, `BIT`, `UNION`,
`GEOMETRY` and `VARIANT`. The shared wire matrix is in
[type compatibility](../type-compatibility.md), and the product contract is in
[the type system](../type-system.md).

Shared rules:

- Extended scalar types are created with SQL `CREATE TABLE`; Flight clients
  append or overwrite into an existing table.
- Arrays of extended scalar types keep their native DuckDB type in SQL, the
  catalog and `mdp_get_ddl`, but are exposed as text arrays at protocol
  boundaries: PostgreSQL `text[]`, Flight `list<string>`. Nested arrays are
  lists of lists of strings. Arrays of pguint types and ENUM arrays keep their
  custom PostgreSQL array OIDs.
- PostgreSQL displays `UNION`/`GEOMETRY` as the generic text types
  `mdp.union`/`mdp.geometry`; use `mdp_get_ddl` for executable DDL.
- Values of all new types are available as exact text through the PostgreSQL
  interface; clients that support Arrow use native Arrow where it is exact and
  explicit string extensions otherwise.

Client pages:

- [Python client](python-client.md)
- [SQLAlchemy](sqlalchemy.md)
- [Superset](superset.md)
- [Airflow](airflow.md)
- [Spark](spark.md)
- [Kafka Connect](kafka-connect.md)
- [psql / psycopg](psql-psycopg.md)
- [pgJDBC / DBeaver PostgreSQL](dbeaver-pgjdbc.md)
- [Flight SQL JDBC / DBeaver Flight SQL](flight-sql-jdbc.md)
- [dbt](dbt.md)
- [Power BI](powerbi.md)
