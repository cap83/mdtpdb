# Power BI

Shared wire mapping: [type compatibility](../type-compatibility.md). Contract: [type system](../type-system.md).

Scope: Power BI Desktop with MDTPDB's PostgreSQL connector (Npgsql).

Power BI reads through the PostgreSQL wire:

- built-in mappings: `HUGEINT` numeric, `TIMETZ` time, `TIMESTAMP_S`/`MS`
  timestamp, `INTERVAL` interval, `BIT` varbit;
- custom `mdp` types: `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`,
  `TIMESTAMP_NS`, `UNION`, `GEOMETRY`, `VARIANT` arrive as user-defined/text
  values;
- extended arrays arrive as `text[]`; pguint/ENUM arrays keep custom array OIDs.

Power BI's Npgsql type inference for unknown OIDs and any driver-specific
display/edit limitations are outside the automated new-type matrix. Use
explicit casts to text in the query or a derived table when a report requires a
stable string representation. `mdp.union`/`mdp.geometry` are generic display
types; use `mdp_get_ddl` for native DDL. New type ingestion should use SQL DDL
and Flight; PostgreSQL DML for extended types is not part of the minimum
lifecycle.
