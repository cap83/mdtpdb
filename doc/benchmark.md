# Benchmark: MDTPDB SELECT and INSERT

Benchmark report for MDTPDB 0.7.x, measured on the test host with TPC-H SF10
and matched per-operation resources.

## Test stand

- CPU: AMD Ryzen 9 5900X 12-Core Processor; 12 physical cores / 24 hardware
  threads (`CPU(s): 24`, 2 threads per core).
- RAM: 31 GiB.
- Disk: local SSD.
- OS: Manjaro Linux, kernel `6.18.68-1-MANJARO`.
- MDTPDB 0.7.3 native systemd service (PostgreSQL port 55450, Arrow Flight
  port 58850).
- DuckDB 1.5.4 in-process (PyArrow 24.0.0); ClickHouse 26.12.7.8 in the
  `chbench` Docker container (HTTP port 18123).

**Resource matching.** For each measured query/operation we try to allocate
the same resources to the compared sides: **4 threads and 2 GiB** per
operation. DuckDB is limited with `SET threads=4` / `memory_limit='2GiB'`;
MDTPDB uses per-session resources (and for ingestion, the worker process cap);
ClickHouse uses per-query `max_threads=4`, `max_insert_threads=1`, and
`max_memory_usage=2147483648`. This is an attempt to compare at equal
per-operation limits, not a claim that every path is perfectly symmetrical:
for example, the MDTPDB Flight ingestion writer is single-stream and has no
per-insert thread knob, while ClickHouse has separate read/write thread
settings. Those remaining differences are called out in the sections below.

## 1. SELECT: DuckDB vs MDTPDB on the same files

**Goal:** measure the product-layer overhead of MDTPDB when both sides execute
the same queries over the same Parquet files with the same resource limits.

Setup:

- MDTPDB database `bench_tpch_flight_1m`: 60 `lineitem` Parquet files plus the
  other TPC-H tables. DuckDB reads those same Parquet files directly.
- Both sides: 4 threads / 2 GiB.
- Session warmed with `SELECT 42`; one warm-up pass, then 3 measured runs.
- Selected TPC-H queries: Q1, Q3, Q6, Q9. Session startup is not in the trace.
- Result rows matched. Q1 values were checked exactly; Q3/Q6/Q9 matched by
  returned row count.

| Query | MDTPDB client, ms | DuckDB direct, ms | MDTPDB client / DuckDB | MDTPDB execute, ms | Execute difference |
|---:|---:|---:|---:|---:|---:|
| Q1 | 862.4 | 806.0 | +7.0% | 815.6 | +1.2% |
| Q3 | 604.8 | 555.9 | +8.8% | 558.1 | +0.4% |
| Q6 | 360.8 | 314.7 | +14.7% | 316.8 | +0.7% |
| Q9 | 1425.5 | 1373.4 | +3.8% | 1377.6 | +0.3% |

MDTPDB `execute` matches DuckDB within about 1%. The remaining client-side
difference is 46-56 ms per query.

Server-side trace breakdown:

| Query | execute | setup_enum | metadata | parse | rewrite | result_return | All non-execute |
|---:|---:|---:|---:|---:|---:|---:|---:|
| Q1 | 95.12% | 4.24% | 0.23% | 0.17% | 0.12% | 0.06% | 4.88% (41.8 ms) |
| Q3 | 93.05% | 6.11% | 0.31% | 0.19% | 0.20% | 0.09% | 6.95% (41.7 ms) |
| Q6 | 88.81% | 10.15% | 0.37% | 0.22% | 0.22% | 0.10% | 11.19% (39.9 ms) |
| Q9 | 96.97% | 2.57% | 0.18% | 0.09% | 0.10% | 0.04% | 3.03% (43.1 ms) |

Conclusion: the overhead of MDTPDB's own query path is small relative to
execution. SQL parsing, metadata and rewrite together are under 1% of the
server trace. The visible fixed overhead is mainly `setup_enum`: the session
worker re-registers all enum types from the global metadata on every query.
That is the first optimization candidate, not the SQL rewrite path.

## 2. SELECT: ClickHouse vs MDTPDB on matching schema

**Goal:** compare SELECT after both engines were loaded with the same TPC-H
SF10 rows into empty databases through their APIs, with approximately matching
column types.

Setup:

- New empty databases. Same DuckDB TPC-H SF10 source; 1M-row batches.
  MDTPDB loaded via Arrow Flight, ClickHouse via HTTP `FORMAT ArrowStream`.
  DDL and source generation are excluded.
- Both sides: 4 threads / 2 GiB per query. MDTPDB used per-session resources;
  the service worker process cap was 4 GiB. ClickHouse used `max_threads=4`,
  `max_memory_usage=2 GiB`, `join_use_nulls=1`.
- ClickHouse target types are close to the MDTPDB/Arrow schema: `Int64` for
  BIGINT, `Int32` for INTEGER, `Decimal(15,2)`, `String` for VARCHAR, `Date`.
  Tables use `MergeTree ORDER BY tuple()` (no primary key or sorting) to avoid
  an index/sort asymmetry. MDTPDB tables were auto-created from the Arrow
  batches. For `lineitem`, both sides have the same column order and
  approximately the same types (BIGINT/NUMERIC/TEXT/DATE vs
  Int64/Decimal/String/Date).
- Same SQL for both sides (DuckDB TPC-H query set), Q1/Q3/Q6/Q9; warm
  `SELECT 42`, one warm-up pass, then 3 measured runs. Returned row counts
  matched.

| Query | MDTPDB Flight, ms | ClickHouse HTTP, ms | ClickHouse speedup |
|---:|---:|---:|---:|
| Q1 | 856.9 | 540.4 | 1.59x |
| Q3 | 596.3 | 238.1 | 2.50x |
| Q6 | 346.9 | 208.3 | 1.67x |
| Q9 | 1487.9 | 740.3 | 2.01x |

In this same-schema selected-query comparison ClickHouse is **1.6-2.5x
faster** than MDTPDB. Storage remains different (ClickHouse MergeTree vs
MDTPDB Parquet), and the ClickHouse tables intentionally have no primary key
or sort order; this is not a ranking of ClickHouse's best-tuned schema.

### How to read the ClickHouse gap

This is a synthetic, small-scale comparison: TPC-H SF10, four selected
queries, one stream, warm cache, and one test host. It is not a scaling study.
The 1.6-2.5x ratio observed here cannot be extrapolated to large data volumes
or turned into a general conclusion that ClickHouse is twice as fast as
DuckDB / MDTPDB.

In practice, performance is driven primarily by how well the specific query
is optimized and by the storage and data-access design: partitioning, sorting
or clustering, compression, data pruning, join strategy, and concurrency.

Analysts are unlikely to base decisions on microsecond-level differences;
even a few hundred milliseconds in a sub-second query is often not decisive.
The defensible conclusion from this measurement is that both systems are in
the same order of magnitude by speed, and the 1.6-2.5x factor is a property of
this configuration, not a universal ClickHouse advantage. If the goal is
maximum heavy-analysis throughput, ClickHouse may be the right choice, but not
on the strength of extrapolating this microbenchmark.

## 3. INSERT: MDTPDB Flight vs ClickHouse HTTP API (ArrowStream)

**Goal:** compare comparable batch/API ingestion paths, without Parquet input
and without `clickhouse-client INFILE`.

Setup:

- Both clients read the same rows from the DuckDB TPC-H SF10 source
  using DuckDB with 4 threads / 2 GiB, in 1M-row Arrow batches.
- MDTPDB: Arrow Flight `put`, one `do_put` per Arrow batch; ingestion worker
  process cap 2 GiB.
- ClickHouse: HTTP API, one `POST` per Arrow IPC stream with
  `query=INSERT INTO <table> FORMAT ArrowStream`; `max_threads=4`,
  `max_insert_threads=1`, `max_memory_usage=2 GiB`, `async_insert=0`,
  1M-row insert blocks.
- Source generation and DDL are excluded. One complete load per side.

| Table | MDTPDB Flight, s | ClickHouse HTTP ArrowStream, s |
|---|---:|---:|
| lineitem | 52.22 | 67.78 |
| orders | 9.37 | 10.77 |
| partsupp | 5.82 | 6.08 |
| customer | 1.55 | 1.63 |
| part | 1.65 | 1.50 |
| supplier | 0.21 | 0.08 |
| nation | 0.13 | 0.01 |
| region | 0.08 | 0.003 |
| **Total** | **71.30** | **87.85** |

MDTPDB is about **1.23x faster** in this specific API/format comparison
(1,214,475 vs 985,623 rows/s).

**Why there is no file-based comparison.** MDTPDB's managed table is already a
directory of Parquet files. If Parquet files already exist, the file-level path
for MDTPDB is essentially copying them into the table directory (with catalog
registration as needed), not an API ingestion path. Comparing that with a
client `INSERT`/`INFILE` path would be meaningless. The meaningful MDTPDB
ingestion path is the API path (Arrow Flight), which is what we measure.

**Why ClickHouse uses ArrowStream.** The goal was not to compare every
ClickHouse ingestion mode and pick its fastest one. The goal was to compare
comparable API ingestion paths: MDTPDB Arrow Flight vs ClickHouse HTTP API with
ArrowStream — the closest architectural match for the same Arrow batches over a
network API. Therefore this report is not a ranking of ClickHouse ingestion
formats. ClickHouse documentation recommends **Native** as the most efficient
format and **RowBinary** as an efficient row-binary format; `JSONEachRow` is
described as expensive to parse. The earlier `INFILE FORMAT Parquet` result
(25.9 s) is a client/file path, not an API comparison, and is not part of this
report.

## Limitations

- Both SELECT comparisons cover four representative queries (Q1/Q3/Q6/Q9), not
  the full 22-query suite; the full suite was not re-run with matched
  resources.
- Insert results are one full TPC-H SF10 load per side.
- In the DuckDB comparison MDTPDB and DuckDB read the same Parquet layout;
  the ClickHouse SELECT comparison uses ClickHouse MergeTree against MDTPDB
  Parquet. The ClickHouse SELECT tables intentionally have no primary key or
  sort order.
- DuckDB native-storage numbers, ClickHouse default-resource numbers and
  ClickHouse `INFILE Parquet` are intentionally not used in these comparisons.

## Sources

- [matched-resource DuckDB SELECT results](../tools/benchmark/results/matched-resource-select-trace.json)
- [same-schema MDTPDB SELECT results](../tools/benchmark/results/mdtpdb-select-same-schema-4t2g.json)
- [same-schema ClickHouse SELECT results](../tools/benchmark/results/clickhouse-select-same-schema-4t2g.json)
- [MDTPDB Arrow insert results](../tools/benchmark/results/mdtpdb-insert-arrow-matched-resources.json)
- [ClickHouse ArrowStream insert results](../tools/benchmark/results/clickhouse-insert-arrow-matched-resources.json)
- [Benchmark scripts](../tools/benchmark/README.md)
