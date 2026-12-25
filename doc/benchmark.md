# Benchmark: TPC-H SF10

Current query benchmark for MDTPDB 0.7.3 with same-host comparison baselines,
measured over TPC-H SF10 and 22 standard queries on 2026-12-26 (MSK). The
MDTPDB benchmark tool is
[`tools/tpch_benchmark.py`](../tools/tpch_benchmark.py).

> **TPC-H query benchmark, not a certified TPC-H result.** This run uses the
> standard query set and data generator, but not the official refresh
> functions, the TPC-H throughput-test stream set, or an audited result
> validation. It is intended for regression and relative comparisons on the
> stated hardware; it is not a performance guarantee.

## Method

- **Data:** TPC-H SF10 generated once with DuckDB 1.5.4's `tpch` extension
  (`CALL dbgen(sf=10)`): 8 tables, 86,586,082 rows. The DuckDB source file is
  2,669,948,928 bytes; `lineitem` has 59,986,052 rows.
- **MDTPDB:** imported with
  `mdp_import_duckdb('/tmp/tpch-sf10.db', 'bench_tpch_sf10')` in 14.6 s; the
  database occupies 3.3 GiB in 8 parquet files. Queries use the 22
  `tpch_queries()` statements, Q11 FRACTION `0.00001` for SF10, and the
  DuckDB/PG-query-set CTE form of Q15. Client: `psycopg` 3.3.10 on the
  benchmark host over `localhost` to PostgreSQL port 55450; execution and
  client-side `fetchall()` are timed.
- **ClickHouse:** 26.12.7.8, official `clickhouse/clickhouse-server:latest`
  Docker image (digest
  `sha256:66f19bae0ad009625f8b474cf0946ab483b7b74303e4e7db310e1e477f12e050`).
  The same SF10 values were exported from DuckDB to Parquet and loaded into
  the schema from ClickHouse's `tests/benchmarks/tpc-h/init.sql`. Stored size:
  2,286,833,729 bytes in MergeTree tables. Queries are the official ClickHouse
  `tests/benchmarks/tpc-h/queries` files; Q11 uses `query_11_sf10.sql`, Q15
  uses an equivalent single-statement CTE form, and `join_use_nulls=1` is set.
  Client: persistent HTTP connection on the benchmark host to port 18123;
  execution and response reading are timed.
- **DuckDB reference:** 1.5.4 direct in-process Python API on the same source
  database, using the same query set. This is an engine reference, not a
  client/server protocol comparison.
- **Schedule:** one warm-up stream of all 22 queries, then three measured
  streams. Values in the table are medians of the three measured runs; the
  total is the median of the three whole-stream times. No concurrent workload;
  OS page cache is warm after warm-up.
- **Result check:** all 22 queries completed successfully in all three engines
  and returned identical result row counts. This is a row-count check, not a
  full value-level TPC-H validation. Q11 deliberately returns 8,685 rows at
  SF10 after applying the required scale-specific FRACTION.

## Test bench

- AMD Ryzen 9 5900X 12-Core Processor, 24 logical CPUs;
- 31 GiB RAM, no swap; local SSD;
- Linux 6.18.68-1 (Manjaro);
- MDTPDB 0.7.3 native systemd service at `192.168.0.147`, PostgreSQL port
  55450; `sessions.max_sessions: 50`, per-session threads/memory automatic,
  worker limits `process_memory_mb: 4096`, `cgroup_memory_mb: 24576`;
- ClickHouse 26.12.7.8 container on the same host, HTTP port 18123.

## Results

Warm-cache, single-stream TPC-H SF10 query medians, seconds:

| Query | MDTPDB 0.7.3 | ClickHouse 26.12 | DuckDB 1.5.4 direct | Rows |
|---:|---:|---:|---:|---:|
| 1 | 0.560 | 0.183 | 0.095 | 4 |
| 2 | 0.198 | 0.071 | 0.038 | 100 |
| 3 | 0.412 | 0.116 | 0.072 | 10 |
| 4 | 0.295 | 0.098 | 0.116 | 5 |
| 5 | 0.498 | 0.111 | 0.078 | 5 |
| 6 | 0.228 | 0.089 | 0.020 | 1 |
| 7 | 0.488 | 0.137 | 0.065 | 4 |
| 8 | 0.581 | 0.110 | 0.078 | 2 |
| 9 | 1.292 | 0.419 | 0.418 | 175 |
| 10 | 0.530 | 0.220 | 0.201 | 20 |
| 11 | 0.143 | 0.044 | 0.025 | 8,685 |
| 12 | 0.296 | 0.204 | 0.053 | 2 |
| 13 | 0.818 | 0.266 | 0.270 | 45 |
| 14 | 0.342 | 0.076 | 0.062 | 1 |
| 15 | 0.322 | 0.128 | 0.049 | 1 |
| 16 | 0.231 | 0.069 | 0.100 | 27,840 |
| 17 | 0.473 | 0.213 | 0.067 | 1 |
| 18 | 0.838 | 0.323 | 0.331 | 100 |
| 19 | 0.489 | 0.234 | 0.103 | 1 |
| 20 | 0.447 | 0.119 | 0.056 | 1,804 |
| 21 | 1.445 | 0.367 | 0.292 | 100 |
| 22 | 0.201 | 0.061 | 0.053 | 7 |
| **Total median** | **11.170** | **3.693** | **2.651** | |

The three MDTPDB whole-stream times were 11.049 s, 11.170 s and 11.176 s;
ClickHouse: 3.742 s, 3.584 s and 3.693 s; DuckDB direct: 2.614 s, 2.728 s and
2.651 s. In this setup ClickHouse is about **3.0x faster** than MDTPDB and
direct DuckDB about **4.2x faster** for this warm, single-stream query workload.

## How to read this comparison

- **Same data, different storage paths.** MDTPDB reads its 3.3 GiB parquet
  store through its session/PostgreSQL layer. ClickHouse reads a 2.13 GiB
  MergeTree store over HTTP. The DuckDB reference reads its own 2.5 GiB
  database file in-process. This is not a storage-engine or protocol-isolated
  comparison.
- **MDTPDB vs DuckDB is not an engine comparison.** MDTPDB embeds DuckDB, but
  the direct DuckDB reference has no SQL front-end/session worker, PostgreSQL
  wire protocol, result conversion, or MDTPDB file layout. The gap measures the
  cost of the MDTPDB product layer plus those storage/protocol differences; it
  should not be read as "DuckDB vs MDTPDB engine".
- **ClickHouse vs MDTPDB is the most directly relevant server comparison here**:
  both are accessed by a client over localhost on the same host with warm
  cache and the same logical data. Even so, HTTP vs PostgreSQL wire, ClickHouse
  MergeTree vs MDTPDB parquet, query-file dialects, and Q15 formulation differ.
- **Single-stream results are not throughput.** TPC-H official throughput uses
  multiple concurrent query streams and refresh work. These numbers do not
  predict concurrent-user behavior, ingestion speed, or cold-cache latency.
- **Do not compare with public TPC-H numbers directly.** Published results may
  use other scale factors, hardware, engine settings, result validation,
  storage, or direct/native clients. A claimed TPC-H result also requires
  refresh functions, throughput testing, and an audit.
- **The result check is row counts only.** It caught scale-parameter mistakes
  (for example Q11) and query failures, but it is not a full value-level
  validation.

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

Run the MDTPDB query benchmark from a host with DuckDB and psycopg (the tool
obtains the 22 queries from the DuckDB `tpch` extension and applies the Q11
scale-specific FRACTION):

```bash
python tools/tpch_benchmark.py \
  --host 127.0.0.1 --pg-port 55450 --user admin --password secret \
  --database bench_tpch_sf10 --runs 3 --warmup 1 \
  --json-out tpch-sf10.json
```

On a host without DuckDB, generate `[{"query": 1, "sql": "..."}, ...]` from
`tpch_queries()` elsewhere and pass it with `--queries-json`; the query set is
the only reason the tool needs DuckDB.

For ClickHouse, start the benchmark container on the same host:

```bash
docker run -d --name chbench --ulimit nofile=262144:262144 \
  -e CLICKHOUSE_SKIP_USER_SETUP=1 \
  -p 18123:8123 -p 19000:9000 \
  -v /tmp/tpch-sf10-parquet:/tpch:ro \
  clickhouse/clickhouse-server@sha256:66f19bae0ad009625f8b474cf0946ab483b7b74303e4e7db310e1e477f12e050
```

The query files and schema are in ClickHouse's
[`tests/benchmarks/tpc-h`](https://github.com/ClickHouse/ClickHouse/tree/master/tests/benchmarks/tpc-h):
use `init.sql`, `settings.json` (`join_use_nulls=1`), and the 22
`queries/query_*.sql` files; use `query_11_sf10.sql` for Q11 at SF10. Load the
same TPC-H Parquet export into the MergeTree tables, then time the queries over
a persistent HTTP connection. Q15 is executed as an equivalent CTE statement
so it is comparable to the MDTPDB/PG query form.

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
