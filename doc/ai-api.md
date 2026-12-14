# Node API for planners / AI nodes

This branch adds the Flight-facing methods needed by an external planner. The
source requirements are kept in the `aidsql` project:
`docs/NEEDS-mdtpdb.md`.

All actions except `health` and `login` require a normal Flight session
(`login` first; actions use the session middleware).

## Materialize / CTAS

Action:

```text
materialize
```

Payload:

```json
{
  "database": "main",
  "schema": "public",
  "table": "joined",
  "sql": "SELECT ...",
  "mode": "create"
}
```

`sql` may be a `SELECT`, or a full `CREATE TABLE ... AS SELECT` /
`CREATE OR REPLACE TABLE ... AS SELECT`. `mode` is `create` (default) or
`overwrite`; the result contains `rows`, `bytes`, `files` and the catalog
coordinates. The query is executed in the calling session and exported by the
session process directly to parquet.

Flight SQL also accepts `CREATE TABLE ... AS SELECT`; it returns an empty
result stream after the server-side materialization.

## Catalog, parts and statistics

```text
list_tables    {database?, schema?}
table_parts    {database?, schema?, table?, limit?}
table_stats    {database, schema, table, columns?, sample_rows?}
```

- `list_tables` returns accessible tables with row/byte/file counts,
  partition metadata and column types.
- `table_parts` returns each parquet part (partition label, path, rows, bytes,
  row groups, and parquet min/max/null statistics).
- `table_stats` returns approximate NDV and top-k per column from a bounded
  sample, plus the exact total rows/files. `full` reports whether the whole
  table was sampled.

`information_schema` is handled by the session DuckDB; it no longer raises the
old 3D000 error for Flight SQL, but it only reflects session-local objects.
Use `list_tables` for the MDTPDB catalog. `mdp.*` system views (including
`mdp.table_sizes` and `mdp.table_partitions`) work through Flight SQL.

## Fragment facts

Action:

```text
execute_fragment {sql}
```

It executes the SQL in the calling session and returns one fact object with
`query_id`, `done`, `rows`, `bytes`, `elapsed_seconds` and the result schema.
The result is consumed by the server; this action is for facts/statistics, not
for returning the Arrow stream. Use materialize when the fragment must become
a permanent table.

## Streaming ingest and node-to-node copy

`do_put` now consumes the Arrow stream batch by batch (`FlightStreamReader`
chunks). It never calls `reader.read_all()`. The first batch may create or
overwrite the table; subsequent batches append. This keeps server memory bounded
by the incoming batch size.

Action:

```text
copy_table {
  source_uri, source_user, source_password, source_database?, source_schema?,
  source_table, target_database?, target_schema?, target_table, mode?
}
```

The destination node connects to the source Flight node, streams the source
query through its own process and writes batches into the target table. Data
does not pass through the coordinator client. Credentials must be supplied
explicitly. This implementation copies whole tables; `copy_part`/ticket-level
part transfer is not implemented yet.

## Partitions and bootstrap actions

```text
list_partitions   {database?, schema?, table?}
add_partition     {database, schema, table, name, lower, upper | values}
drop_partition    {database, schema, table, name}
detach_partition  {database, schema, table, name, target}
ensure_database   {name, location?}
register_folder   {database?, schema?, table, location, tags?}
```

`list_partitions` requires a superuser. Partition add/drop/detach and
register/ensure use the same catalog permission checks as their SQL forms.
SQL operations over an explicit list of parts/partitions (without creating a
catalog table) are not implemented yet.

## Health

`health` now includes a `node` object:

- CPU percent, load average;
- memory total/used/available;
- free data-disk bytes;
- disk read/write bytes/ops per second and latency;
- network RX/TX bytes/packets per second;
- active sessions/queries;
- `sample_interval_seconds` and `sampled_at` (UTC freshness).

Some fields are platform-dependent (`None` where the dependency-free sampler
cannot obtain them).

## Current limitations

- `materialize` targets must be unpartitioned; replacing a partitioned table
  is rejected.
- `table_stats` is a bounded sample, not a persisted NDV/histogram catalog.
- `copy_table` copies a whole table; part-level transfer and ``copy_part`` are
  not implemented.
- `execute_fragment` returns final facts only; it does not stream intermediate
  progress events.
- `UPDATE`/`DELETE` on partitioned tables and partition compaction remain
  unimplemented from the partitioning branch.
