# Flight SQL JDBC / DBeaver Flight SQL

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: Arrow Flight SQL through the Arrow Flight SQL JDBC driver / DBeaver
Flight SQL connection.

Flight SQL carries Arrow, not PostgreSQL OIDs. The server uses the same Arrow
types as the Python client:

- native Arrow: `HUGEINT` (`decimal128`), `TIME_NS`, `TIMESTAMP_S`/`MS`/`NS`,
  `INTERVAL`, `UNION` (sparse union), `GEOMETRY` (binary with geoarrow
  metadata);
- string values/extensions: `UHUGEINT`, `BIGNUM`/`VARINT`, `TIMETZ`, `BIT`,
  `VARIANT`;
- extended arrays: `list<string>` (nested lists of strings).

The JDBC driver must map these Arrow types to JDBC values; its own type map may
expose string extensions as `VARCHAR`, binary geometry as `VARBINARY`, and may
not support Arrow union or all time units. This path does not carry the
custom `mdp.*` PostgreSQL type names. Use the PostgreSQL JDBC path when custom
PostgreSQL type metadata is required, or the Python Arrow client when native
Arrow types are required.

This client path is not covered by the automated new-type matrix in 0.7.2;
the JSON Flight SQL JDBC limitation remains documented in
[tool compatibility](../tool-compatibility.md).
