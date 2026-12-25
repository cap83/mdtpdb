# dbt

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: `dbt-postgres` models using MDTPDB's PostgreSQL frontend.

dbt reads and writes through SQL, mostly as PostgreSQL text values. It has no
MDTPDB-specific type mapping:

- custom `mdp` scalar types are ordinary user-defined types to dbt; values
  reach models as exact strings and can be cast in SQL;
- extended arrays are `text[]` on the wire; use `mdp_get_ddl` for native array
  definitions;
- `mdp.union`/`mdp.geometry` are generic display names, so dbt-generated DDL
  cannot reliably recreate union signatures or geometry types;
- new type ingestion through dbt should use SQL DDL and Flight (or cast text
  explicitly); the extended-type lifecycle does not require SQL DML.

This path is not covered by the automated new-type matrix; verify a model's
generated DDL with `mdp_get_ddl` before using custom types in materializations.
