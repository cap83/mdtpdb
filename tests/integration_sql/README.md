# SQL regression tests

These are end-to-end SQL tests against a real MDTPDB server. They are separate
from the fast unit suite (`tests/unit`) and are **skipped by default** unless
`MDTPDB_TEST_RUN=1`.

GitHub Actions runs this suite only for a release (`v*` tag or manual
`workflow_dispatch`). For ordinary development, run the local scripts below;
branch pushes do not start CI.

## What is covered

- database/schema/table creation and `CREATE TABLE ... AS SELECT`;
- `SHOW DATABASES` / `SHOW SCHEMAS` / `SHOW TABLES`;
- CTE, window functions, `QUALIFY`, `SEMI JOIN`, `ANTI JOIN`, `UNNEST`,
  DuckDB `PIVOT`, three-part names and cross-database joins;
- `CREATE VIEW` and strict view permissions (caller needs the base-table grant);
- table/schema/view `GRANT` and `REVOKE`;
- `CREATE`/`DELETE` grants for CTAS and `DROP TABLE`;
- cross-database permissions;
- `COMMENT` handling and prepared statements (including CTAS);
- SQLAlchemy Core through `mdtpdb-sqlalchemy`: connection through psycopg,
  schema/table/view/column reflection, parameterized SELECT, synchronous DML
  and schema-qualified queries;
- dbt Core through `dbt-postgres`: `debug`, view/table models, seed, timestamp
  snapshot, generic data tests and incremental delete+insert, merge-alias,
  microbatch and append models with the example compatibility macros;
- TEMP vs permanent table resolution: native TEMP DML capabilities, temporary
  shadowing of unqualified names, schema-qualified catalog access, and
  permanent DML with qualified targets, subqueries/`USING` and commented
  `WAIT` statements;
- roles: `CREATE ROLE`, `GRANT role TO user`, inheritance, default
  privileges, membership revoke, `DROP ROLE`;
- superuser-only checks (`42501`);
- superuser system views;
- DuckDB function/operator coverage: all catalog names are classified,
  blocked functions must return `42501`, 1,364 generated simple scalar/aggregate
  signatures are planned with `LIMIT 0`, and 41 operator expressions are
  evaluated.

## Function and operator coverage

`coverage/duckdb_functions.json` is generated from `duckdb_functions()` by:

```bash
.venv/Scripts/python.exe testing/build_function_coverage.py
```

The manifest contains all 3,327 DuckDB 2.0.1 overloads (1,166 names), their
parameters/types, the blocked-function policy and 1,364 executable smoke cases
for simple scalar/aggregate signatures. `test_function_operator_coverage.py`
checks:

- every function name exposed by the live server is classified;
- every blocked name returns `42501`;
- every generated simple signature resolves/plans through MDTPDB;
- operators from arithmetic to lists, structs, maps, JSON, lambdas and dates.

The generated `LIMIT 0` checks validate parsing, rewriting, type resolution and
transport. They do not replace semantic tests for every overload: table
functions, macros, complex parameter/return types and extension-specific
functions stay in the inventory but may not have a direct smoke call. Add
targeted cases for those when a feature is introduced.

## Run against a new image

Linux/Git Bash:

```bash
tests/integration_sql/run_sql_tests.sh
```

PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File tests\integration_sql\run_sql_tests.ps1
```

Both scripts:

1. build the image (unless `SKIP_BUILD=1`);
2. start a temporary container on ports `55460` / `58840` / `9092`;
3. run pytest with `MDTPDB_TEST_RUN=1`;
4. remove the container afterwards (set `KEEP=1` to keep it for debugging).

The test host needs psycopg and, for the dbt test, dbt Core with the
PostgreSQL adapter:

```text
python -m pip install "psycopg[binary]" "dbt-core==1.11.17" "dbt-postgres==1.11.0"
```

Set `MDTPDB_DBT_EXE` to use a specific dbt executable; otherwise the test looks
for `dbt` on `PATH` and skips when it is not installed.

To run against an existing image:

```bash
IMAGE=mdtpdb:local SKIP_BUILD=1 tests/integration_sql/run_sql_tests.sh
```

To run against an already running server:

```bash
export MDTPDB_TEST_RUN=1
export MDTPDB_TEST_HOST=127.0.0.1
export MDTPDB_TEST_PORT=55460
export MDTPDB_TEST_ADMIN_INITIAL_PASSWORD=secret
export MDTPDB_TEST_ADMIN_PASSWORD=secret123
python -m pytest tests/integration_sql -m integration -q
```

The suite creates unique `sqltest_<random>` databases, users and roles; it is
intended for a disposable test instance. It never reuses names between runs.

`test_catalog_persistence.py`, `test_catalog_replication.py`,
`test_live_topics.py`, `test_dbeaver_jdbc.py`, `test_pg_catalog_views.py`,
`test_powerbi.py`, `test_dbt.py`, `test_sqlalchemy_prereqs.py` and
`test_sqlalchemy.py` start
their own short-lived server so they can test restart persistence, Flight
loading, catalog commands, system functions, joins, metadata backup, the
DBeaver/JDBC handshake, pg_catalog/information_schema answers, dbt models and
SQLAlchemy Core. Set
`MDTPDB_TEST_SERVER_EXE` to run the topic suite against a built server (for
example `dist/mdtpdb/mdtpdb.exe`). Set
`MDTPDB_TEST_RIFFQ_TYPE_PATCH=1` when the riffq wheel includes the
`riffq-type-compat.patch` (the type matrix otherwise skips). Set `MDTPDB_TEST_EXTERNAL_ONLY=1` when only
an externally started server is available; self-started tests are then skipped.
