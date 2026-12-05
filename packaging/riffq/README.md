# riffq passthrough spike

This directory contains the patch for the local riffq fork used to test
bypassing DataFusion for ordinary user SQL.

## What it changes

- adds `Server.set_query_passthrough(enabled=True)` (Python wrapper:
  `RiffqServer.set_query_passthrough`);
- routes `SELECT`, `WITH`, `INSERT`, `UPDATE`, `DELETE` without parameters
  directly to the host;
- keeps `pg_catalog`, `information_schema`, `SHOW`, `SET`, transactions and
  PostgreSQL session/version functions on the DataFusion router;
- drops trailing comments after the final semicolon in the simple-query batch
  splitter, so `SELECT ...; -- note` is one statement.

## Apply

The patch targets riffq `release-0.4.1`:

```bash
git clone https://github.com/ybrs/riffq.git
cd riffq
git checkout release-0.4.1
git apply /path/to/riffq-passthrough.patch
pip wheel . --no-deps -w wheels
```

## MDTPDB switch

The fork support is opt-in and harmless with the official wheel:

```bash
MDTPDB_RIFFQ_PASSTHROUGH=1 python src/server.py --config config/server.yaml
```

`MdtpPostgresServer` logs `pg: riffq query passthrough enabled` when the
method is present and the variable is set.

## Spike results (Linux, MDTPDB 0.0.5)

Verified on a separate test container:

- `SELECT 1; -- tail` works;
- `SELECT mdtpdb_uptime_seconds(); -- 14.035` works;
- `ASOF JOIN` with DuckDB `ON` syntax works without `mdtpdb_query`;
- CTE and joins on temporary tables work;
- `pg_catalog` / `information_schema` queries still go through DataFusion;
- `current_database()`, `current_user`, `session_user`, `current_setting()`
  and `version()` return the PostgreSQL values;
- `current_schema()` still returns `public`.

Known gaps for a production fork:

- parameterized statements still take the DataFusion path and hit the
  existing `$1` binding limitation;
- `ALTER DEFAULT PRIVILEGES` / `REGISTER TABLE` passthrough was not part of the
  tested build; they can be added to the classifier later;
- Windows wheel, upstream PR and the fork repository still need to be set up.
