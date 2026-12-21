# dbt example for MDTPDB

A small dbt project that demonstrates the checked MDTPDB support:

- `stg_orders` — view materialization over `public.raw_orders`;
- `orders_summary` — table materialization;
- `orders_incremental` — incremental delete+insert model;
- `orders_merge` — `incremental_strategy: merge` alias to delete+insert;
- `orders_microbatch` — monthly microbatch model over the event-time source;
- `orders_append` — incremental append model;
- `orders_snapshot` — timestamp snapshot;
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
      (2, 'new', 20.0, TIMESTAMP '2026-02-02 10:00:00') WAIT 30;
  ```

## Run

The checked profile uses environment variables:

```bash
export MDTPDB_DBT_HOST=127.0.0.1
export MDTPDB_DBT_PORT=5432
export MDTPDB_DBT_DBNAME=main
export MDTPDB_DBT_SCHEMA=dbt_dev
export MDTPDB_DBT_PASSWORD=secret123

dbt seed     --profiles-dir . --project-dir .
dbt debug    --profiles-dir . --project-dir .
dbt run      --profiles-dir . --project-dir . \
  --event-time-start 2026-01-01 --event-time-end 2026-03-01
dbt snapshot --profiles-dir . --project-dir .
dbt test     --profiles-dir . --project-dir .
```

Run the commands from this directory. `dbt run` creates the target schema if it
does not exist; run it before `dbt snapshot`. The event-time flags limit
microbatch to the January and February 2026 batches; without them dbt runs all
batches from `begin` to the current time. A second `dbt run` exercises the
incremental paths; updating `raw_orders` and running `dbt snapshot` again
exercises SCD2 history. `dbt debug` also checks that `git` is on `PATH`;
`dbt run`, `dbt test` and `dbt snapshot` do not need it.

## Why the macros are needed

MDTPDB permanent DML is queued unless it ends with `WAIT`. Its DML workers also
cannot read session `TEMP` tables. [`macros/mdtpdb.sql`](macros/mdtpdb.sql)
therefore:

- appends `WAIT 30` to seed, incremental and snapshot DML;
- stages incremental, microbatch and snapshot input in catalog tables in the
  target schema instead of session temp tables;
- runs the snapshot `UPDATE` and `INSERT` separately and drops staging through
  the incremental hooks, merge macro and post-snapshot macro.

`incremental_strategy: merge` with `unique_key` is routed to the same full-row
delete+insert path as a compatibility alias. Native `MERGE` is not implemented;
`merge_update_columns` and `merge_exclude_columns` are rejected explicitly.
Microbatch uses that merge alias per event-time batch; `orders_microbatch`
therefore requires the `event_time` config on the source.

Without these macros, stock `dbt-postgres` still handles `view`, `table` and
data tests, but incremental models can report success before their queued DML
is applied and cannot read the session temp staging relation.
