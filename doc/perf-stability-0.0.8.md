# Stability test — MDTPDB 0.0.8

Date: 2026-12-06  
Host: `Ryzen 5900X + 32 Gb + SSD + Manjaro linux` (24 vCPU, 31 GiB RAM, 466 GB SSD, Docker)

## Goal

Exercise the 0.0.8 image with a realistic analytical dataset, concurrent
readers, parallel ingestion and a connection storm, while recording latency,
errors and system metrics. The target was to find performance limits and
unexpected bugs, not to produce a formal benchmark.

## Instance

- image: `cap83/mdtpdb:0.0.8`
- isolated volume `mdtpdb-perf-data`
- PostgreSQL `55440`, Flight `58820`, metrics `9095`
- TLS off for the test, metrics bearer token enabled
- `sessions.max_sessions=32`, `resource_shares=8`, `memory_fraction=0.7`,
  `threads_per_session=2`, idle timeout 60 s
- data: 58,000,000 rows in `bench_events`, plus four 1.5M-row parallel-load
  tables and 100k `bench_users`

## Load results

| Test | Rows | Time | Throughput |
|---|---:|---:|---:|
| Flight, 1 writer | 6,000,000 | 5.07 s | 1,183,315 rows/s |
| Flight, 4 writers | 6,000,000 | 3.55 s | 1,692,423 rows/s (1.43x) |
| Flight append, 4 writers | 12,000,000 | 7.65 s | 1,568,679 rows/s |
| Flight append, 4 writers | 32,000,000 | 19.10 s | 1,675,727 rows/s |
| Flight append + 8 readers | 8,000,000 | 6.50 s | 1,231,279 rows/s |

No ingestion errors. Disk grew by about 1.55 GB for 58M rows plus the
parallel tables; free space stayed above 210 GB.

## Single-thread queries (58M rows)

Cold/warm medians from the benchmark, plus additional queries:

| Query | Time |
|---|---:|
| `count(*)` cold / warm | 0.576 s / 0.011 s |
| group by category | 0.354 s |
| filter + group by user | 0.522 s |
| join to `bench_users` | 0.925 s |
| `count(distinct user_id)` | 0.396 s |
| top-100 by amount | 0.509 s |
| CTE filter + aggregate | 0.350 s |
| `EXPLAIN` | 0.004 s |
| `EXPLAIN ANALYZE count(*)` | 0.573 s |

## Concurrent readers

Same four benchmark queries, fresh server per phase:

| Readers | Join p95 | Join QPS | Group-by QPS | Slowdown vs 1 reader |
|---:|---:|---:|---:|---:|
| 1 | 0.96 s | 1.07 | 3.3 | 1.00x |
| 4 | 0.20 s | 3.42 | 12.3 | 1.48x |
| 8 | 2.39 s | 3.36 | 12.2 | 2.23x |
| 16 | 4.74 s | 3.37 | 12.2 | 4.08x |
| 32 | 9.54 s | 3.35 | 12.0 | 5.80x |

The join QPS is almost flat from 4 to 32 readers while p95 grows: the server
is not adding throughput beyond roughly 3.3 joins/s, despite CPU staying below
54%. This points at per-session scheduling/isolation or scan I/O rather than a
pure CPU limit.

Mixed 16-thread workload: no errors; p95 was 1.95 s for count/group, 2.48 s
for filter, 2.89 s for join. Mixed 32-thread workload: no errors; p95 was
3.95/4.53/4.68/5.49 s for count/group/filter/join.

## Connection storm

`select 1` on each new connection, all launched in parallel:

| Connections | Success | Failed | Average | p95 |
|---:|---:|---:|---:|---:|
| 64 | 64 | 0 | 7.41 s | 11.94 s |
| 128 | 128 | 0 | 14.57 s | 24.57 s |

All connections eventually succeeded, but latency scales with the number of
simultaneous sessions. The configured `max_sessions=32` behaved as a queue,
not as a fast `53300` rejection. A connection pool or proxy should cap active
sessions before clients see these delays.

## Resource use

- CPU max: **53.96%** of the 24-vCPU host
- load average 1 min max: **9.1**
- memory used max: **11.8 GiB** of 31 GiB
- available memory min: **20.2 GiB**
- disk used delta: **~1.55 GB**
- no OOM, no server exceptions, no failed queries in server logs
- one `mdtpdb_errors_total` increment came from an invalid client-side
  metadata query, not from the workload

## Findings

1. 0.0.8 stayed stable through 58M rows, 32 concurrent analytical sessions,
   64–128 connection storms, and concurrent ingestion while reading.
2. The main scalability limit observed is concurrent query latency, not
   crashes or memory pressure. Join throughput plateaus at ~3.3 QPS after
   four readers.
3. Connection setup is expensive: 128 simultaneous connections took ~25 s
   wall time. Idle sessions accumulate (up to 31 idle observed), so a pool is
   important.
4. Parallel ingestion scales to about 1.4x with four writers; it is not a
   linear scale-out, but it is stable and showed no catalog/compaction races
   during the write-while-read phase.
5. Disk usage is modest: ~27 bytes per stored row for this schema. The test
   never approached the disk limit.

## Hardware recommendations

- Current 24 vCPU / 31 GiB is sufficient for 58M rows and 32 concurrent
  sessions; do not buy more RAM for this dataset.
- For 64+ concurrent clients or 100M+ row scans, target **32+ vCPU and
  64 GiB RAM** and keep data on NVMe. The observed CPU headroom suggests the
  next limit is concurrency/session overhead rather than raw CPU.
- Put **PgBouncer or another pooler** in front of MDTPDB and cap active
  sessions at 32 (or the tested limit). This avoids the 12–25 s connection
  storm latency.
- Use 4 parallel Flight writers for ingestion; more writers are a candidate
  for the next test, but four already give a stable 1.4x.
- For dashboards, pre-aggregate marts or cache repeated joins: at 32 readers
  the join p95 is ~9.5 s, while single-thread is ~0.9 s.

## Raw data

The test instance and raw CSV/metrics remain on the test host:

```
/home/anton/mdtpdb-perf/results/system.csv
/home/anton/mdtpdb-perf/results/metrics.log
```
