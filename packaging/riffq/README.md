# riffq passthrough spike

This directory contains the patch for the local riffq fork used to test
bypassing DataFusion for ordinary user SQL.

## What it changes

- adds `Server.set_query_passthrough(enabled=True)` (Python wrapper:
  `RiffqServer.set_query_passthrough`);
- routes `SELECT`, `WITH`, `INSERT`, `UPDATE`, `DELETE` without parameters
  directly to the host;
- routes parameterized `INSERT`/`UPDATE`/`DELETE` with a `WAIT` suffix to the
  host so the host can bind values and queue permanent DML (parameterized
  SELECTs stay on DataFusion);
- keeps `pg_catalog`, `information_schema`, `SHOW`, `SET`, transactions and
  PostgreSQL session/version functions on the DataFusion router;
- drops trailing comments after the final semicolon in the simple-query batch
  splitter, so `SELECT ...; -- note` is one statement;
- streams Arrow batches lazily so a portal page does not require the full result
  to be materialised (`riffq-streaming.patch`).

## Type compatibility patch

`riffq-type-compat.patch` is applied after the passthrough patch. It covers
the Arrow-to-PG cases that are unambiguously wrong:

- `TIME32/TIME64` — encoded as PostgreSQL `time` instead of NULL;
- `INTERVAL/DURATION` — encoded as PostgreSQL `interval` instead of NULL;
- `UINT64` — advertised/encoded as `numeric`, preserving values above
  `i64::MAX`;
- `JSON` — fields carrying the `arrow.json` extension marker advertise
  PostgreSQL JSON OID `114`.
- `pgJDBC` `TypeInfoCache` — OID parameters are decoded and the
  `pg_type/current_schemas` lookup is routed to the host, so DBeaver can
  inspect `INTERVAL` columns.
- Power BI / Npgsql — queries using unqualified `pg_*` catalog relations
  (`pg_type`, `pg_namespace`, `pg_proc`, ...) stay on DataFusion and resolve
  through `pg_catalog` instead of `public`.
- Power BI table aliases `"$Table"` — only real `$n` placeholders outside
  quoted strings/identifiers keep a query on DataFusion; a quoted dollar sign
  is not mistaken for a bind parameter.
- `UUID` — `mdtpdb.uuid` marker -> PostgreSQL UUID OID `2950`;
- `BIT` — `mdtpdb.bit` marker -> PostgreSQL `varbit` OID `1562`;
- `LIST` — NULL elements are now encoded as PostgreSQL array NULLs;
- `LIST` — element-aware PostgreSQL array OIDs (`bool[]`, `int2[]`, `int4[]`,
  `text[]`, `uuid[]`, `json[]`, etc.) from the `mdtpdb.pg_array` marker;
  nested lists are rendered as multidimensional array literals; array rows are
  always sent in PG text format;
- session database — `set_connection_database` rebuilds one live connection's
  catalog context so `USE` updates `information_schema`/`pg_catalog` without a
  reconnect;
- `TIMETZ` — `mdtpdb.timetz` marker -> PostgreSQL `timetz` OID `1266`; the
  worker supplies the value as text with its offset. Queries with this type
  may be slower because the worker wraps the result to cast `TIMETZ` to text.
- pgJDBC 42.7.15 catalog lookups use `OPERATOR(pg_catalog.=)`; riffq
  normalizes the built-in operator spellings before DataFusion plans them, so
  `TypeInfoCache.getPGType` works for custom enum OIDs.
- pguint-compatible unsigned types — `UTINYINT`/`USMALLINT`/`UINTEGER`/`UBIGINT`
  map to `mdp.uint1`/`uint2`/`uint4`/`uint8` custom OIDs; enum-like metadata
  carries scalar/array OIDs and fields use text format. The same generic custom
  OID mapping serves `mdp.uint16`, `mdp.time_ns`, `mdp.timestamp_ns`,
  `mdp.bignum`, `mdp.union`, `mdp.geometry` and `mdp.variant`; their values are
  sent as text. `HUGEINT`, `TIMETZ`, `INTERVAL`, `BIT` and `TIMESTAMP_S/MS`
  keep their built-in PostgreSQL mappings.
- ENUM types — the lazy Python source reports catalog enum types
  (`enum_types()`); the patched `datafusion_pg_catalog` crate emits `pg_type`
  and `pg_enum` rows; `mdtpdb.pg_enum*` field metadata maps scalar and array
  results to the custom PostgreSQL enum OIDs. Enum fields use text format.

`TIMETZ` preserves the offset when DuckDB still has it; old parquet tables can
already contain UTC-normalized values. `TIME_NS` and `TIMESTAMP_NS` are exposed
as custom text types in `mdp`; Flight keeps their native nanosecond Arrow
types.

## Licensing and modifications

The upstream riffq and pgwire code is dual-licensed under Apache-2.0 and MIT.
MDTPDB's patches are Copyright 2026 Anton Kocherin and are provided under
Apache-2.0. See `THIRD_PARTY_NOTICES.md`, `licenses/riffq/MODIFICATIONS.md` and
`licenses/pgwire/MODIFICATIONS.md`. The `*-mdtpdb-notice.patch` files add the
required modification notice to every modified source file.

## Apply

The patches target riffq `release-0.4.1`. The final notice patch adds the
MDTPDB modification notice required by Apache-2.0 section 4(b); it is applied
after all functional patches. The corresponding license texts and modification
notices are in `licenses/riffq/`, `licenses/pgwire/` and
`licenses/pg_catalog/`. The enum patch requires the separately patched
`datafusion_pg_catalog` crate from `packaging/pg_catalog/`; the pguint patch
(`riffq-pg-uint.patch`) relies on that crate's fixed `mdp.uint*` type rows.

```bash
git clone https://github.com/ybrs/riffq.git
cd riffq
git checkout release-0.4.1
git apply /path/to/riffq-passthrough.patch
git apply /path/to/riffq-type-compat.patch
git apply /path/to/riffq-user-catalog.patch
git apply /path/to/riffq-streaming.patch
git apply /path/to/riffq-comment-passthrough.patch
git apply /path/to/riffq-param-wait.patch
git apply /path/to/riffq-bind-placeholder.patch
git apply /path/to/riffq-pg-arrays.patch
git apply /path/to/riffq-mdtpdb-notice.patch
git apply /path/to/riffq-session-database.patch
git apply /path/to/riffq-enum.patch
git apply /path/to/riffq-pg-operator.patch
git apply /path/to/riffq-pg-uint.patch

# pgwire is vendored and patched by the Docker build as well:
curl -fsSL https://static.crates.io/crates/pgwire/pgwire-0.42.1.crate -o /tmp/pgwire.crate
tar -xzf /tmp/pgwire.crate -C ..
git -C ../pgwire-0.42.1 apply /path/to/pgwire-portal.patch
git -C ../pgwire-0.42.1 apply /path/to/pgwire-mdtpdb-notice.patch
printf '\n[patch.crates-io]\npgwire = { path = "../pgwire-0.42.1" }\n' >> Cargo.toml

pip wheel . --no-deps -w wheels
```

## MDTPDB switch

The fork support is opt-in and harmless with the official wheel:

```bash
MDTPDB_RIFFQ_PASSTHROUGH=1 python -m mdtpdb.server --config config/server.yaml
```

`MdtpPostgresServer` logs `pg: riffq query passthrough enabled` when the
method is present and the variable is set.

## Spike results (Linux, MDTPDB 0.0.7)

Verified on a separate test container:

- `SELECT 1; -- tail` works;
- `SELECT mdp_uptime_seconds(); -- 14.035` works;
- `ASOF JOIN` with DuckDB `ON` syntax works without `mdp_query`;
- CTE and joins on temporary tables work;
- `pg_catalog` / `information_schema` queries still go through DataFusion;
- `current_database()`, `current_user`, `session_user`, `current_setting()`
  and `version()` return the PostgreSQL values;
- `current_schema()` still returns `public`.

Known gaps for a production fork:

- parameterized SELECTs still take the DataFusion path (parameterized DML
  with `WAIT` is routed to the host since `riffq-param-wait.patch`);
- `ALTER DEFAULT PRIVILEGES` / `REGISTER TABLE` passthrough was not part of the
  tested build; they can be added to the classifier later;
- Windows wheel, upstream PR and the fork repository still need to be set up.
