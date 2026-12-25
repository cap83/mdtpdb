# Benchmark: TPC-H SF10

Current query benchmark for MDTPDB 0.7.3: the standard 22-query TPC-H query
set at scale factor 10, measured over the PostgreSQL wire protocol on
2026-12-26 (MSK). The benchmark tool is
[`tools/tpch_benchmark.py`](../tools/tpch_benchmark.py).

> **TPC-H query benchmark, not a certified TPC-H result.** This run uses the
> standard query set and data generator, but not the official refresh
> functions, the TPC-H throughput-test stream set, or an audited result
> validation. It is intended for regression comparisons on the stated
> hardware; it is not a performance guarantee.

## Method

- **Data:** TPC-H SF10 generated with DuckDB 1.5.4's `tpch` extension
  (`CALL dbgen(sf=10)`) on the benchmark host: 8 tables, 86,586,082 rows,
  2,669,948,928 bytes in the DuckDB source file. `lineitem` has 59,986,052
  rows.
- **Import:** `mdp_import_duckdb('/tmp/tpch-sf10.db', 'bench_tpch_sf10')`
  imported the 8 tables in **14.6 s**. The resulting MDTPDB database occupies
  **3.3 GiB** in 8 parquet files. Data generation took 66.1 s; both setup times
  are informational and are not part of the query times below.
- **Query set:** the 22 queries returned by DuckDB's
  `tpch_queries()` function, executed in query-number order.
- **Client:** `psycopg` 3.3.10 on the benchmark host, over `localhost` to
  PostgreSQL port 55450; SQL execution and client-side `fetchall()` are timed.
- **Schedule:** one warm-up stream of all 22 queries, then three measured
  streams. Every value in the table is the **median of the three measured
  runs**; the total is the median of the three whole-stream times.
- **State:** MDTPDB 0.7.3, DuckDB 1.5.4, patched riffq 0.4.1, OS page cache
  warm after the warm-up stream, no concurrent workload.
- **Result check:** all 22 queries completed successfully and their result row
  counts matched a direct DuckDB 1.5.4 run on the same source database. This is
  a row-count check, not a full value-level TPC-H validation.

## Test bench

- AMD Ryzen 9 5900X 12-Core Processor, 24 logical CPUs;
- 31 GiB RAM, no swap; local SSD;
- Linux 6.18.68-1 (Manjaro);
- MDTPDB 0.7.3 native systemd service at `192.168.0.147`, PostgreSQL port
  55450;
- `sessions.max_sessions: 50`; per-session threads and memory are automatic
  (`threads_per_session: 0`, `memory_per_session_mb: 0`);
- worker limits configured as `process_memory_mb: 4096` and
  `cgroup_memory_mb: 24576`.

## Results

Warm-cache, single-stream TPC-H SF10 query medians:

| Query | Median, s | Rows | | Query | Median, s | Rows |
|---:|---:|---:|---|---:|---:|---:|
| 1 | 0.586 | 4 | | 12 | 0.318 | 2 |
| 2 | 0.220 | 100 | | 13 | 0.834 | 45 |
| 3 | 0.436 | 10 | | 14 | 0.365 | 1 |
| 4 | 0.320 | 5 | | 15 | 0.346 | 1 |
| 5 | 0.522 | 5 | | 16 | 0.253 | 27,840 |
| 6 | 0.247 | 1 | | 17 | 0.496 | 1 |
| 7 | 0.509 | 4 | | 18 | 0.849 | 100 |
| 8 | 0.602 | 2 | | 19 | 0.504 | 1 |
| 9 | 1.309 | 175 | | 20 | 0.466 | 1,804 |
| 10 | 0.544 | 20 | | 21 | 1.439 | 100 |
| 11 | 0.116 | 0 | | 22 | 0.215 | 7 |

The three measured whole-stream times were 11.481 s, 11.487 s and 11.601 s;
the median total was **11.487 s**. The slowest median query was Q21
(1.439 s) and the fastest was Q11 (0.116 s).

## Reproduction

Generate the SF10 DuckDB source on the benchmark host, then import it into a
throwaway MDTPDB database:

```bash
/opt/mdtpdb/.venv/bin/python - <<'PY'
import duckdb
con = duckdb.connect("/tmp/tpch-sf10.db")
con.execute("INSTALL tpch")
con.execute("LOAD tpch")
con.execute("CALL dbgen(sf=10)")
con.close()
PY

psql "postgresql://admin@127.0.0.1:55450/main" \
  -c "SELECT * FROM mdp_import_duckdb('/tmp/tpch-sf10.db', 'bench_tpch_sf10')"
```

Run the query benchmark from a host with DuckDB and psycopg (the tool obtains
the 22 queries from the DuckDB `tpch` extension):

```bash
python tools/tpch_benchmark.py \
  --host 127.0.0.1 --pg-port 55450 --user admin --password secret \
  --database bench_tpch_sf10 --runs 3 --warmup 1 \
  --json-out tpch-sf10.json
```

On a host without DuckDB, generate `[{"query": 1, "sql": "..."}, ...]` from
`tpch_queries()` elsewhere and pass it with `--queries-json`; the query set is
the only reason the tool needs DuckDB.

## CI performance gate

`tools/perf_gate.py` remains a broad CI smoke gate: it loads 500,000 rows
through Flight, verifies `snappy` managed-file compression and measures three
read queries. Default thresholds are at least 50,000 rows/s and at most 5 s per
query; they can be overridden with arguments. It protects against
order-of-magnitude regressions and compression-policy breakage, not TPC-H
microbenchmark noise. `--stream-compression none|lz4|zstd` controls Flight
stream compression independently of the checked `parquet.compression` file
setting.

## Historical measurements

The earlier synthetic Windows snapshot (3M rows) and the 1B-row partitioned dev
run (0.3.4 image) were removed from this page: they predated the current
storage/session model and are not comparable to MDTPDB 0.7.3.
`tools/benchmark.py` remains available for rough non-standard load/query
checks, but its output is not a TPC-H result.
