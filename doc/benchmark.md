# Benchmark: Loading and Queries

Measurements on synthetic data: `tools/benchmark.py`.

> **Historical snapshot, not a performance guarantee.** Numbers depend on
> hardware, DuckDB version, parquet layout, cache state and concurrent load.
> Re-run `tools/benchmark.py` on your deployment before making capacity decisions.


## Test Bench

- Windows, 12 CPU, 23.8 GiB RAM, local SSD;
- Python 3.12, DuckDB 1.5.4, pyarrow 24.0.0;
- server local (`127.0.0.1`), compaction disabled;
- `sessions`: `max_sessions: 8`, `resource_shares: 5`, `memory_fraction: 0.8`
  → share ≈ 2 cores (12 // 5), `share` mode;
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

## Reproduction

```powershell
# server
.\\.venv\\Scripts\\python.exe -m mdtpdb.server --config .runtime\\server.yaml

# measurement: loading + queries, 4 readers
.\\.venv\\Scripts\\python.exe tools\\benchmark.py --pg-port 55447 --flight-port 58830

# queries only on already loaded data, 8 readers
.\\.venv\\Scripts\\python.exe tools\\benchmark.py --skip-insert --readers 8 --pg-port 55447 --flight-port 58830
```
