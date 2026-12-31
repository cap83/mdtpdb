# Benchmark tools

[Benchmark report](../../doc/benchmark.md) and the scripts used to produce its
measurements. These are benchmark utilities, not part of the server runtime.

Main entry points:

- `tpch_benchmark.py` — 22-query TPC-H benchmark over MDTPDB Arrow Flight.
- `tpch_benchmark_pg.py` — the same query benchmark over PostgreSQL.
- `tpch_load_benchmark.py` — TPC-H Flight loader with configurable batch rows.
- `matched_select_mdtpdb.py`, `matched_select_duckdb.py` — same-file SELECT
  comparison for DuckDB vs MDTPDB, 4 threads / 2 GiB.
- `select_mdtpdb_same_schema.py`, `select_clickhouse_same_schema.py`,
  `ch_select_schema.sql` — same-schema ClickHouse vs MDTPDB SELECT comparison.
- `matched_insert_mdtpdb_arrow.py`, `matched_insert_clickhouse_arrow.py` —
  comparable API insert comparison: Flight `put` vs HTTP `FORMAT ArrowStream`.

Additional files are supporting ClickHouse/DuckDB helpers and earlier
variants, including the non-API `clickhouse-client INFILE` reference scripts.
The report uses the API/ArrowStream main entry points above.

`results/` contains the selected raw JSON result files referenced by the
report. Some scripts use local `/tmp` paths and fixed benchmark database names;
adjust them for the host before running. No real server passwords or private
host addresses are stored here; use the password argument/env available in the
individual script.
