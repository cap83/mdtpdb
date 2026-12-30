# MDTPDB modifications to datafusion_pg_catalog

MDTPDB uses `datafusion_pg_catalog` pinned to upstream commit
`b39f8bc995ab7d88146e20fdca3fd37b6f80c912`. The upstream project is
https://github.com/ybrs/pg_catalog. Upstream license texts are included in
this directory as `LICENSE-APACHE` and `LICENSE-MIT`.

MDTPDB redistributes a patched copy of the crate while building riffq. The
modifications add user-defined ENUM types and pguint-compatible unsigned
types to the lazy catalog emulation:

- `EnumTypeDef` and the `LazyCatalogSource::enum_types` callback;
- `pg_type` rows for enum types and their automatic array types;
- `pg_type` rows for the fixed `mdp` system types `uint1`/`uint2`/`uint4`/
  `uint8`/`uint16`, `time_ns`, `timestamp_ns`, `bignum`, `union`, `geometry`
  and `variant`, and their `_uint*`/`_name` array types;
- a lazy `pg_enum` provider with labels in declaration order;
- enum delegation in `CombinedCatalogSource`;
- `format_type` registration after the lazy providers are installed, so
  user-defined enum and unsigned OIDs resolve to their names.

The additional `packaging/pg_catalog/pg-catalog-mdtp-functions.patch` appends
the public MDTPDB `mdp_*` functions to the embedded `pg_proc` snapshot using
the current database's `mdp` schema OID. The enum/type changes are in
`packaging/pg_catalog/pg-catalog-enums.patch`. A separate
`pg-catalog-mdtpdb-notice.patch` adds the MDTPDB modification notice to the
modified source files. Modifications are Copyright 2026 Anton Kocherin and
are provided under the Apache License 2.0; they are not endorsed by the
upstream authors.
