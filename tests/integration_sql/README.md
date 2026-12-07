# SQL regression tests

These are end-to-end SQL tests against a real MDTPDB server. They are separate
from the fast unit suite (`tests/unit`) and are **skipped by default** unless
`MDTPDB_TEST_RUN=1`.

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
- roles: `CREATE ROLE`, `GRANT role TO user`, inheritance, default
  privileges, membership revoke, `DROP ROLE`;
- superuser-only checks (`42501`);
- superuser system views.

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

The test host needs psycopg:

```text
python -m pip install "psycopg[binary]"
```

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
