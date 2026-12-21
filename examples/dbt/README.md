# dbt example for MDTPDB

A small dbt project that demonstrates the checked MDTPDB support:

- `stg_orders` — view materialization over `public.raw_orders`;
- `orders_summary` — table materialization;
- `orders_incremental` — incremental delete+insert model;
- `orders_append` — incremental append model;
- `orders_statuses` — CSV seed;
- generic `unique` and `not_null` data tests;
- MDTPDB compatibility macros for synchronous DML, seed loading and incremental
  staging.

The full support contract and limitations are in
[`doc/dbt.md`](../../doc/dbt.md).

## Prerequisites

- a running MDTPDB server;
- dbt Core with the PostgreSQL adapter:

  ```bash
  python -m pip install "dbt-core==1.11.17" "dbt-postgres==1.11.0"
  ```

- a source table in the selected database:

  ```sql
  CREATE TABLE public.raw_orders (
      id INTEGER,
      status VARCHAR,
      amount DOUBLE,
      sold_at TIMESTAMP
  );
  ```

  Add a few rows; for example:

  ```sql
  INSERT INTO public.raw_orders VALUES
      (1, 'paid', 10.0, TIMESTAMP '2026-01-01 10:00:00'),
      (2, 'new', 20.0, TIMESTAMP '2026-01-02 10:00:00') WAIT 30;
  ```

## Run

The checked profile uses environment variables:

```bash
export MDTPDB_DBT_HOST=127.0.0.1
export MDTPDB_DBT_PORT=5432
export MDTPDB_DBT_DBNAME=main
export MDTPDB_DBT_SCHEMA=dbt_dev
export MDTPDB_DBT_PASSWORD=secret123

dbt seed  --profiles-dir . --project-dir .
dbt debug --profiles-dir . --project-dir .
dbt run   --profiles-dir . --project-dir .
dbt test  --profiles-dir . --project-dir .
```

Run the commands from this directory. `dbt run` creates the target schema if it
does not exist. A second `dbt run` exercises the incremental delete+insert path.
`dbt debug` also checks that `git` is on `PATH`; `dbt run` and `dbt test` do
not need it.

## Why the macros are needed

MDTPDB permanent DML is queued unless it ends with `WAIT`. Its DML workers also
cannot read session `TEMP` tables. [`macros/mdtpdb.sql`](macros/mdtpdb.sql)
therefore:

- appends `WAIT 30` to seed and incremental DML;
- stages incremental input in a catalog table in the target schema instead of
  a session temp table;
- drops the staging table through the incremental model's pre/post hooks.

Without these macros, stock `dbt-postgres` still handles `view`, `table` and
data tests, but incremental models can report success before their queued DML
is applied and cannot read the session temp staging relation.
