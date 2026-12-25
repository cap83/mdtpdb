# Airflow

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: `mdtpdb-airflow` — `MdtpdbFlightHook` and
`MdtpdbFlightLoadOperator`.

Airflow is a **loader only**; the package does not expose a typed read API.
The operator reads Parquet, CSV or JSONL into one Arrow table and sends it
through Arrow Flight.

- For a new table the server uses the Arrow schema. Strings become `VARCHAR`;
  extended scalar types are not inferred. Create the target table with SQL
  `CREATE TABLE` before loading extended types.
- In an existing table, send extended scalar values as strings (`UHUGEINT`,
  `BIGNUM`, `TIME_NS`, `TIMETZ`, `TIMESTAMP_*`, `INTERVAL`, `BIT`, `UNION`
  JSON, `GEOMETRY` WKT, `VARIANT` JSON). HUGEINT can be sent as Decimal(38,0) or
  string.
- Extended arrays must arrive as an Arrow list of strings (JSON strings for
  UNION/VARIANT elements, WKT for geometry); they are stored logically as the
  native DuckDB array and exposed as text arrays.
- The operator does not inspect target column types; a schema/type mismatch is
  reported by MDTPDB.

`mdp.union` and `mdp.geometry` are not executable DDL aliases; use
`mdp_get_ddl` for the target table script.
