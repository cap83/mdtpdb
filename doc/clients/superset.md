# Superset

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: `mdtpdb-superset` (SQLAlchemy 1.4 dialect and Superset 6.1 engine spec).

Reflection reads `information_schema.columns` and now preserves custom types:

- `mdp` scalar types reflect as `MDTPDBUserDefinedType` (`mdp.uint16`,
  `mdp.time_ns`, `mdp.timestamp_ns`, `mdp.bignum`, `mdp.union`,
  `mdp.geometry`, `mdp.variant`);
- arrays of extended scalar types reflect as `ARRAY(TEXT)` because the
  PostgreSQL wire type is `text[]`; the native DuckDB type remains in
  `mdp_get_ddl`;
- pguint arrays and ENUM arrays reflect as `ARRAY(MDTPDBUserDefinedType)`;
- built-in `HUGEINT`, `TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`, `INTERVAL` and
  `BIT` keep their PostgreSQL mappings.

SQL Lab sees exact string values for custom columns; chart type inference is
still SQLAlchemy/Superset's generic user-defined-type handling. For charts that
need numeric/bucket/time behavior, cast explicitly in SQL or create a derived
dataset. `mdp.union` and `mdp.geometry` are display types; obtain executable
DDL from `mdp_get_ddl`.

## Special cases

- Do not rely on Superset's automatic chart typing for `mdp.*` columns.
- Extended arrays are `text[]`; array element semantics are server-side SQL
  array functions, not native Superset list types.
- `TIMETZ` remains a PostgreSQL time value; any offset limitation of the
  DBAPI/driver applies.
