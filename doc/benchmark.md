# Benchmark: Loading and Queries

Measurements on synthetic data: `tools/benchmark.py`.

> **Historical snapshot, not a performance guarantee.** Numbers depend on
> hardware, DuckDB version, parquet layout, cache state and concurrent load.
> Re-run `tools/benchmark.py` on your deployment before making capacity decisions.

## CI performance gate

`tools/perf_gate.py` is a broad CI smoke gate: it loads 500,000 rows through
Flight, verifies `snappy` managed-file compression and measures three read
queries. Default thresholds are at least 50,000 rows/s and at most 5 s per
query; they can be overridden with arguments. The CI Docker job runs the gate
inside the container next to the server. It protects against order-of-magnitude
regressions and compression-policy breakage, not microbenchmark noise.
`--stream-compression none|lz4|zstd` controls Flight stream compression
independently of the checked `parquet.compression` file setting.


## Test Bench

- Windows, 12 CPU, 23.8 GiB RAM, local SSD;
- Python 3.12, DuckDB 1.5.4, pyarrow 24.0.0;
- server local (`127.0.0.1`), compaction disabled;
- `sessions`: `max_sessions: 8`; this is the historical share model with
  `resource_shares: 5` / `memory_fraction: 0.8` (both settings have since been
  removed), so the numbers below predate the physical-core auto model:
  share ≈ 2 cores (12 // 5), `share` mode;
- data: `bench_events` — 3,000,000 rows, 8 columns
  (`id`, `ts`, `category`, `region`, `amount`, `qty`, `flag`, `user_id`);
  12 parquet files, **57.7 MB** (compressed parquet);
  `bench_users` — 100,000 rows, 0.6 MB (for the JOIN).

Loading — Flight (`do_put`, append) in chunks of 250,000 rows; queries — via
PostgreSQL. Parallel measurements: all connections open a session in advance
(`select 1`), then wait for a barrier and start simultaneously — session creation
time is not included in the wall clock.

## Insertion

| Mode | Time | Speed | Speedup |
|---|---:|---:|---:|
| single thread, 12 chunks | 3.16 s | 948,000 rows/s | — |
| 4 parallel writers (750k each, different tables) | 3.00 s | 1,001,000 rows/s | **1.06x** |

Before the optimization, 4 writers gave 0.69x (656,000 rows/s): the parquet write
happened under the catalog lock. Now the file is written outside the lock (to a temporary file
followed by `os.replace`), and under the lock there is only the manifest update and
snapshot publication. The remaining limit is the serialization of catalog saving
(`save` + `publish` on every append) and data transfer by the client.

## Queries

The `bench_events` table (3M rows), single thread — the median of 3 runs after
warm-up; "cold" — the very first run (reading parquet from disk).

| Query | Cold | Single thread (warm) |
|---|---:|---:|
| `count(*)` | 0.68 s | 0.011 s |
| `group by category` (count/sum/avg, top-10) | 0.058 s | 0.053 s |
| `filter amount > 500` + group by user_id (top-10) | 0.116 s | 0.121 s |
| `join users` + group by segment | 0.195 s | 0.202 s |

Only `count(*)` turned out to be cold: the first query reads the footers of all
parquet files; the rest already ran on a warmed OS cache (the 57 MB fit
entirely).

### Parallel, 4 Connections (within 5 shares)

12 executions of each query (4 connections × 3).

| Query | wall | mean | p95 | qps | slowdown |
|---|---:|---:|---:|---:|---:|
| `count(*)` | 0.05 s | 0.017 s | 0.020 s | 221.6 | 1.56x |
| `group by` | 0.23 s | 0.075 s | 0.084 s | 51.4 | 1.41x |
| `filter+group` | 0.49 s | 0.162 s | 0.172 s | 24.4 | 1.33x |
| `join` | 0.87 s | 0.287 s | 0.306 s | 13.8 | 1.42x |

Within the number of shares, scaling is almost linear: latency grows by
1.3–1.6 times with 4 connections.

### Parallel, 8 Connections (more than 5 shares → `os` mode)

| Query | wall | mean | p95 | qps | slowdown |
|---|---:|---:|---:|---:|---:|
| `count(*)` | 0.11 s | 0.032 s | 0.044 s | 225.4 | 2.94x |
| `group by` | 0.42 s | 0.126 s | 0.144 s | 57.5 | 2.18x |
| `filter+group` | 0.97 s | 0.294 s | 0.326 s | 24.7 | 2.61x |
| `join` | 1.76 s | 0.535 s | 0.604 s | 13.7 | 2.85x |

In `os` mode each session gets `threads = cpus // active_queries`
(for 8 queries — 1 thread), so the total thread pool does not exceed the number of
cores. Throughput is limited by the 12 cores: join gives the same ~13.7 qps
as with 4 connections, while latency grows by 2.2–2.9 times.

## Conclusions

1. Single-threaded loading — ~950k rows/s; parallel loading is now ~1.0M rows/s
   (1.06x instead of 0.69x).
2. Aggregates over 3M rows — tens of ms, JOIN — ~0.2 s on a warmed cache.
3. Below `resource_shares`, parallel queries scale almost linearly.
4. After the shares are exceeded, `os` mode divides the cores between active queries
   without inflating the number of threads; further growth is limited by the physical cores.
5. The reserve for loading is catalog saving and snapshot publication on every
   append (can be batched) and data transfer by the client.

## Large partitioned dataset (Ryzen 5900X + 32 Gb + SSD + Manjaro linux, 0.4-dev)

Separate manual run on the Ryzen 5900X + 32 Gb + SSD + Manjaro linux development stand, not the Windows 3M-row
benchmark above. The server is the 0.3.4 image with a read-only source overlay
from `feature/partitioning-040`; `mdp_version()` reports `0.3.4`.

**Stand:** 24 CPU, 31.2 GiB RAM, 466 GiB disk; container sessions use 4 threads
and 5 GiB each.

**Data:** `events_facts` has 1,000,000,000 rows and 15 columns (`BIGINT`,
`TIMESTAMP`, `DATE`, `VARCHAR`, `DOUBLE`, `INTEGER`, `BOOLEAN`,
`DECIMAL(10,2)`). It is RANGE-partitioned by `event_date` into 60 monthly
partitions (`2022-01`..`2026-12`), one parquet file per partition, total
36,310,239,782 bytes (36.3 GB, about 605 MB per partition). Additional tables:
`users_dim` 5M rows, `products_dim` 1M rows, and `events_probe` 5M rows
(one partition, five files).

### Loading

| Operation | Rows | Time | Throughput |
|---|---:|---:|---:|
| Flight 1M-row batch (generate + `do_put`) | 1M | ~5.4 s | ~185k rows/s |
| Server-side flat CTAS | 1B | 794.4 s | 1.26M rows/s |
| In-place monthly repartition | 1B | 311.2 s | 3.21M rows/s |
| CTAS + repartition | 1B | 1105.6 s (~18.4 min) | ~905k rows/s |

A 10M-row check took 7.94 s for CTAS plus 2.40 s for repartitioning. The
`users_dim` 5M CTAS took 4.42 s; the `products_dim` 1M CTAS took 0.52 s.
Extrapolating the Flight rate to 1B gives about 1.5 h, which is why the
server-side CTAS path was used for the large table.

### Queries

Single session, warmed OS cache, one warm-up run followed by the median of
three measurements; no concurrent load.

| Query | Rows matched | First run | Warm median |
|---|---:|---:|---:|
| `count(*)` for one day | 604,800 | 0.650 s | 0.012 s |
| `count(*)` for one month | 16,666,666 | 0.069 s | 0.051 s |
| `count(*)` for the whole table | 1,000,000,000 | 0.085 s | 0.092 s |
| one-day JOIN with `users_dim`, grouped by country | 604,800 | — | 0.046 s |

`count(*)` benefits from parquet metadata. The day filter prunes to one
partition (`EXPLAIN` reports `p2023_06` and one file). The numbers are
indicative rather than a guarantee; re-run on the target hardware and data
layout.

## Reproduction

```powershell
# server
.\\.venv\\Scripts\\python.exe -m mdtpdb.server --config .runtime\\server.yaml

# measurement: loading + queries, 4 readers
.\\.venv\\Scripts\\python.exe tools\\benchmark.py --pg-port 55447 --flight-port 58830

# queries only on already loaded data, 8 readers
.\\.venv\\Scripts\\python.exe tools\\benchmark.py --skip-insert --readers 8 --pg-port 55447 --flight-port 58830
```
