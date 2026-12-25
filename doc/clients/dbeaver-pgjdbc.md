# pgJDBC / DBeaver PostgreSQL

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: the PostgreSQL JDBC path (DBeaver PostgreSQL connection, pgJDBC).

The `mdp` scalar types are present in `pg_type` and arrive as
`Types.OTHER`/`String`; values are exact text. `HUGEINT` arrives as numeric
(`BigDecimal`), `TIMESTAMP_S`/`TIMESTAMP_MS` as timestamp, and `INTERVAL` as
`PGInterval`.

Special cases:

- `TIMETZ`: pgJDBC `ResultSet.getObject()` maps it to `java.sql.Time` and loses
  the offset. `getString()` preserves the offset (verified with pgJDBC
  42.7.7). DBeaver display/edit behavior depends on the cell reader; for exact
  values use `getString` or cast to `text`.
- Extended arrays are `text[]`; DBeaver shows them as arrays of strings. They
  are not custom array types.
- pguint and ENUM arrays keep their custom array OIDs and resolve through
  `pg_type`.
- DBeaver-generated PostgreSQL DDL uses generic `mdp.union`/`mdp.geometry` for
  these types; it can lose the union signature and geometry type. Use
  `mdp_get_ddl` for executable scripts.
- `UNION` values are text JSON with the member tag; `GEOMETRY` is text WKT;
  `VARIANT` is text JSON.
