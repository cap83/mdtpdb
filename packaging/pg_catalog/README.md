# datafusion_pg_catalog enum patch

MDTPDB pins `datafusion_pg_catalog` at commit
`b39f8bc995ab7d88146e20fdca3fd37b6f80c912`. The `riffq` enum and pguint
support requires the patched crate: it adds `EnumTypeDef`, the `enum_types`
lazy-callback hook, `pg_type` rows for enum/array and the fixed `mdp` system
types (pguint-compatible unsigned types plus `uint16`, `time_ns`,
`timestamp_ns`, `bignum`, `union`, `geometry` and `variant`), a lazy
`pg_enum` provider, enum delegation in `CombinedCatalogSource`, and
re-registers `format_type` after the lazy catalog is installed. The fixed
system type rows are emitted only for the `mdp` schema, so they appear in every
database that has the system schema.

The Docker build clones the pinned crate, applies
`pg-catalog-enums.patch`, `pg-catalog-mdtp-functions.patch` and
`pg-catalog-mdtpdb-notice.patch`, and points riffq's Cargo.toml at the patched
path with a `[patch]` section. The functions patch appends the public MDTPDB
`mdp_*` functions to the embedded `pg_proc` snapshot for the current database's
`mdp` schema OID, so DBeaver's Functions list and other `pg_proc` consumers can
discover them.

Manual use:

```bash
git clone https://github.com/ybrs/pg_catalog /src/pg_catalog
git -C /src/pg_catalog checkout b39f8bc995ab7d88146e20fdca3fd37b6f80c912
patch -p1 -d /src/pg_catalog < packaging/pg_catalog/pg-catalog-enums.patch
patch -p1 -d /src/pg_catalog < packaging/pg_catalog/pg-catalog-mdtp-functions.patch
patch -p1 -d /src/pg_catalog < packaging/pg_catalog/pg-catalog-mdtpdb-notice.patch
```

The license texts and MDTPDB modification notice are in
`licenses/pg_catalog/`.
