# dbt support

Type behavior for the new types: [dbt](clients/dbt.md).

dbt is the SQL transformation layer for MDTPDB. It is not a data-loading path:
load source tables with Arrow Flight (or small SQL writes), then let dbt build
views, tables and data tests over them.

MDTPDB speaks the PostgreSQL protocol, so dbt connects through the standard
`dbt-postgres` adapter. The checked stack is `dbt-core 1.11.17` with
`dbt-postgres 1.11.0` (dbt v1). The repository example is in
[`examples/dbt`](../examples/dbt/README.md) and the end-to-end test is
[`tests/integration_sql/test_dbt.py`](../tests/integration_sql/test_dbt.py).

## Quick start

Install the adapter:

```bash
python -m pip install "dbt-core==1.11.17" "dbt-postgres==1.11.0"
```

Create the source table used by the example:

```sql
CREATE TABLE public.raw_orders (
    id INTEGER,
    status VARCHAR,
    amount DOUBLE,
    sold_at TIMESTAMP
);
```

Then configure the profile and run dbt from the repository:

```bash
export MDTPDB_DBT_HOST=127.0.0.1
export MDTPDB_DBT_PORT=5432
export MDTPDB_DBT_DBNAME=main
export MDTPDB_DBT_SCHEMA=dbt_dev
export MDTPDB_DBT_PASSWORD=secret123

dbt seed     --profiles-dir examples/dbt --project-dir examples/dbt
dbt debug    --profiles-dir examples/dbt --project-dir examples/dbt
dbt run      --profiles-dir examples/dbt --project-dir examples/dbt \
  --event-time-start 2026-01-01 --event-time-end 2026-03-01
dbt snapshot --profiles-dir examples/dbt --project-dir examples/dbt
dbt test     --profiles-dir examples/dbt --project-dir examples/dbt
```

The profile type is `postgres`; no MDTPDB-specific adapter package is
required. The example contains a view, a table, incremental delete+insert,
merge-alias, microbatch and append models, a seed, a timestamp snapshot,
generic tests and the compatibility macros described below. `dbt debug` also
checks that `git` is on `PATH`; the run/test/snapshot paths do not need it.
Without the event-time flags, microbatch runs every batch from `begin` through
the current time.

## Checked surface

| Feature | Status | Notes |
| --- | --- | --- |
| `view` materialization | checked | dbt creates a temporary view with a parenthesized `SELECT`, then renames it; MDTPDB supports this pattern. |
| `table` materialization | checked | dbt stages a table in the target schema and renames it into place; MDTPDB moves the managed parquet folder with the rename. |
| Generic data tests | checked | `unique` and `not_null` tests run as ordinary `SELECT` queries. |
| `seed` | checked with example macros | The seed macro appends `WAIT 30` to each batched `INSERT`. |
| Incremental `delete+insert` | checked with example macros | Needs the compatibility macros in [`examples/dbt/macros/mdtpdb.sql`](../examples/dbt/macros/mdtpdb.sql). |
| Incremental `append` | checked with example macros | The same macros append `WAIT 30` and use a catalog staging table. |
| Incremental `merge` strategy | checked as alias | Routed to the same full-row delete+insert path; it is not native `MERGE`. `merge_update_columns` and `merge_exclude_columns` are rejected. |
| `microbatch` strategy | checked with example macros | Requires `event_time`, `batch_size`, `begin` and `unique_key`; dbt injects event-time filters, and each batch reaches the merge alias. Per-batch staging is dropped. |
| Timestamp `snapshot` | checked with example macros | Staging is a catalog table; `UPDATE ... FROM` and the history `INSERT` are separate statements with `WAIT`; staging is dropped after the run. |
| Check-strategy snapshots | not certified yet | Do not assume this works without a separate compatibility pass. |

The project-level macros solve two MDTPDB-specific constraints:

- Permanent `INSERT`/`UPDATE`/`DELETE` are queued. A statement ending in
  `WAIT 30` waits for completion, so seed, incremental and microbatch runs do
  not finish before the rows are visible.
- DML queue workers cannot read a session `TEMP` table. The example turns
  dbt's incremental, microbatch and snapshot staging relations into normal
  tables in the target schema and drops them with the model hooks, merge macro
  and post-snapshot macro.
  Snapshot history is still not transactionally atomic: a failure between the
  `UPDATE` and `INSERT` steps can leave a partially updated history.

`view`, `table` and data tests work with the stock adapter without these
macros. Add the example macros to a project before using incremental models
or snapshots.

## Merge strategy

MDTPDB does not implement PostgreSQL `MERGE INTO`. The example nevertheless
accepts `incremental_strategy: merge` when it is configured with `unique_key`:
the strategy macro routes it to the existing full-row `delete+insert` path.
That is useful for projects that already set `merge`, but it is not a native
merge: it replaces the whole row instead of updating only configured columns.
Models that rely on partial updates must not use this alias;
`merge_update_columns` and `merge_exclude_columns` raise a compiler error
instead of being silently ignored. Native `MERGE` remains a separate future
implementation.

## Transaction boundaries

dbt opens transactions and expects `BEGIN`, `COMMIT` and `ROLLBACK`. MDTPDB
accepts these protocol commands as command tags, but they do not provide ACID
isolation or rollback for permanent MDTPDB tables. DDL and queued DML take
effect immediately.

A failed dbt run can therefore leave already-created views/tables or already
applied DML behind. With the example incremental macros, each DML statement
waits for completion; without them, dbt may proceed while permanent DML is
still queued. This is the same boundary documented for the PostgreSQL wire
protocol and SQLAlchemy.

## Server-side compatibility

The dbt slice added the following PostgreSQL-compatible behaviors:

- leading SQL comments (the query comment dbt injects) are ignored when
  parsing catalog commands and permanent DML;
- `CREATE TABLE ... AS (SELECT ...)` and `CREATE VIEW ... AS (SELECT ...)`
  accept the parenthesized query form used by dbt;
- `ALTER TABLE|VIEW ... RENAME TO ...` renames a relation in its current
  schema; a managed table folder is moved with the metadata;
- `INSERT INTO ... (SELECT ...)` accepts a parenthesized query source.

This is deliberately not a full PostgreSQL ALTER implementation. For example,
`CREATE OR REPLACE VIEW` and general column/index DDL are not part of this
slice.

## Version note

The checked path is the dbt v1 stack (`dbt-core` + `dbt-postgres`). dbt v2 is a
separate distribution and was not evaluated in this pass.
