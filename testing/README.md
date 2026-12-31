# Testing and benchmark tooling

Non-runtime developer tooling. Administrator scripts remain in
[`../tools/`](../tools/).

- `benchmark/` — TPC-H and matched MDTPDB/ClickHouse/DuckDB benchmark scripts and
  selected raw results.
- `stabilization/` — mixed-load, parallel-ingest and reader-lease stress scripts.
- `powerbi/` — manual Power BI DAX coverage harness and manifest.
- `perf_gate.py` — deterministic smoke performance gate for CI.
- `build_function_coverage.py` — regenerates the DuckDB function/operator
  coverage manifest under `tests/integration_sql/coverage/`.
- `build_catalog_template.py` — rebuilds `config/catalog_template.duckdb` after
  metadata-model changes.
- `flight_demo.py` — runnable Flight client example.
