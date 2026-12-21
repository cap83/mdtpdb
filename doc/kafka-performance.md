# Kafka Connect performance test

Measured on the 4070 test host on 2026-12-21 with:

- MDTPDB 0.5.3, Kafka 4.4.0, Kafka Connect 4.4.0, Java 17;
- connector `mdtpdb-kafka-connect` 0.1.0;
- 4-partition topic `kafka_perf_orders`;
- connector `mdtpdb-perf-sink`, database `kafka_perf`, table
  `public.perf_orders`;
- schemaful JSON payloads from 10 000 distinct generated records, selected
  randomly by `kafka-producer-perf-test` (about 227 bytes per record);
- producer `acks=all` and `compression.type=lz4`;
- uncompressed Arrow Flight stream;
- `consumer.override.max.poll.records=100000` on the connector.

This dataset intentionally repeats a small generated payload set. It measures
the end-to-end pipeline and Parquet output shape, not worst-case random-data
compression.

## Timings

| Stage | Result |
|---|---:|
| Kafka producer, 10 000 000 records | **6.760 s** |
| Producer throughput | 1 758 705 records/s, 379.83 MB/s |
| Producer latency | avg 0.97 ms, max 230 ms |
| Connector Flight batches | 105 |
| First to last Flight batch | **43.274 s** |
| Median batch | 100 000 rows |
| Batch range | min 7, max 100 000 rows |
| Median interval between batch acknowledgements | 0.3935 s |
| Slowest interval | 0.777 s |
| Tail after producer finished | **40.551 s** |
| Producer start to 10 000 000 rows in the table | **47.311 s** |
| `mdp.dml_queue` rows for `perf_orders` | 0 |

The connector began logging the first Flight batch at `16:05:20.809 MSK`;
the producer ended at `16:05:26.376`; the table reached 10 000 000 rows at
`16:06:06.927`.

## Parquet output

Schema:

```text
id      int32
status  string
amount  double
```

Compression: **SNAPPY**. Encodings: `PLAIN`, `RLE`, `RLE_DICTIONARY`.

The run created 105 DML Parquet files:

- typical 100 000-row file: **~463.5 KB**;
- range: 1 128 bytes / 7 rows to 463 626 bytes / 100 000 rows;
- median size: 463.5 KB;
- one row group per DML file.

Compaction then reduced the active file set:

| Compaction run | Input | Output | Duration |
|---|---:|---:|---:|
| First | 95 files, 42 407 090 bytes | 1 file, 44 368 455 bytes, 9 119 353 rows, 74 row groups | 1.260 s |
| Second | 10 files, 4 152 840 bytes | 1 file, 4 317 101 bytes, 880 647 rows, 8 row groups | 0.365 s |

Final active files:

| File | Bytes | Rows | Row groups |
|---|---:|---:|---:|
| `merged-65ba613e14d9.parquet` | 44 368 455 | 9 119 353 | 74 |
| `merged-49fc5f1f19fb.parquet` | 4 317 101 | 880 647 | 8 |
| **Total** | **48 685 556 (~46.4 MiB)** | **10 000 000** | **82** |

The first compaction run started during ingestion and left 10 smaller DML
files; the second run merged those 10 files. Compaction slightly increased the
byte count in both runs (42.4 MB to 44.37 MB and 4.15 MB to 4.32 MB); row
counts were preserved.

At `16:08:22 MSK` the 105 original DML files were still on disk as
`pending_delete` (46 559 930 bytes). Thus `mdp.table_sizes` reported 107 files
and 90.8 MiB while the active `mdp.compaction_files` rows with
`state = 'manifest'` were the two files above. Pending-delete files are
reclaimed after the configured 300-second grace period.

## Reproduction

Scripts and setup instructions are in
[`examples/kafka/perf`](../examples/kafka/perf/README.md):

- `generate_payloads.py` builds the 10 000 schemaful JSON payloads;
- `produce.sh` runs the 10-million-record producer and prints stage timestamps;
- `wait_for_rows.py` polls the target table and prints the tail and total time;
- `mdtpdb-perf-sink.json` is the connector configuration.

The test artifacts (topic, connector and `kafka_perf.perf_orders`) were left on
the 4070 host for inspection.
