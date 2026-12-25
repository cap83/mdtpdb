# psql / psycopg

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: PostgreSQL wire clients (`psql`, `psycopg` 3).

Reading is exact text for custom types:

| Type | PostgreSQL result |
|---|---|
| `HUGEINT` | `numeric` (OID 1700), psycopg `Decimal` |
| `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`, `TIMESTAMP_NS` | custom `mdp.*` types, psycopg string |
| `TIMETZ` | `timetz` (OID 1266), aware `time` |
| `TIMESTAMP_S`/`TIMESTAMP_MS` | `timestamp` (OID 1114), `datetime`; unit is not exposed |
| `INTERVAL` | `interval` (OID 1186), `timedelta` |
| `BIT` | `varbit` (OID 1562), string |
| `UNION`, `GEOMETRY`, `VARIANT` | custom `mdp.*` types, exact text |
| Arrays of extended scalar types | `text[]` (OID 1009), list of strings; nested arrays are lists of lists |
| pguint / ENUM arrays | custom array OIDs |

`psql` has no typed custom decoders and displays the text; client values remain
exact. `mdp.union`/`mdp.geometry` are generic display types; `mdp_get_ddl`
returns the native DuckDB type. Writing extended types through PostgreSQL SQL
DML is not part of the extended lifecycle guarantee; use SQL DDL plus Flight
ingestion for those types.
