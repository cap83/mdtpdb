# Tool compatibility

This page is the entry point for client and BI tool compatibility work. It
links the tools that are part of the test matrix to their checked scenarios and
to the current Power BI DAX coverage report.

## Contents

- [What we test](#what-we-test)
- [Client type behavior](#client-type-behavior)
- [SQL clients](#sql-clients)
- [Arrow Flight SQL JDBC](#arrow-flight-sql-jdbc)
- [dbt](#dbt)
- [SQLAlchemy](#sqlalchemy)
- [Superset](#superset)
- [Airflow](#airflow)
- [Kafka](#kafka)
- [Spark](#spark)
- [DBeaver](#dbeaver)
- [Power BI DirectQuery](#power-bi-directquery)
  - [Checked DAX functions](#checked-dax-functions)

## What we test

| Area | Tools | What is checked |
| --- | --- | --- |
| PostgreSQL wire clients | `psql`, JDBC/pgJDBC, `psycopg` | Authentication, simple and extended protocol, catalog queries, transactions, cancellation, DML and prepared statements |
| Arrow Flight SQL JDBC | DBeaver (Flight SQL connection), Python `pyarrow` client | Prepared statements, Flight ingest and type metadata; JSON metadata limitation is documented below |
| Catalog and SQL surface | `psql`, JDBC/pgJDBC, DBeaver | `pg_catalog`/`information_schema`, DDL, catalog commands, type metadata and SQL compatibility |
| SQL transformation | dbt Core (`dbt-postgres`) | `debug`, view/table models, seed, snapshot, generic data tests and incremental models with the repository compatibility macros |
| Python SQL toolkit | SQLAlchemy Core (`mdtpdb-sqlalchemy`) | Connection through psycopg, schema/table/view/column reflection, parameterized SELECT, DML with `WAIT` and documented transaction boundaries |
| BI and SQL UI | Apache Superset 6.1 (`mdtpdb-superset`) | Database connection, SQL Lab, table dataset reflection, chart creation and chart data queries |
| Orchestration | Apache Airflow (`mdtpdb-airflow`) | Flight loading through `MdtpdbFlightLoadOperator`, connection type `mdtpdb`, idempotent request ids and an example DAG |
| Streaming | Apache Kafka Connect (`mdtpdb-kafka-connect`) | Flight sink for schemaful records, topic-to-table mapping, batch acknowledgement and idempotent request ids |
| Batch processing | Apache Spark 3.5 (`mdtpdb-spark`) | `DataFrameWriter` Flight sink, append/overwrite/ignore modes, primitive and logical column support |
| GUI/SQL UI | DBeaver | Manual connection, metadata browsing, DDL/SQL editor and data-editing checks |
| BI connector | Power BI Desktop built-in PostgreSQL connector | DirectQuery connection, Npgsql type discovery, session reset and basic report queries |
| BI semantic layer | Power BI Desktop local SSAS | Manual DAX coverage through the local Analysis Services instance |

## Client type behavior

Per-client type behavior for the supported types is documented in
[client type behavior](clients/README.md). It covers PostgreSQL, Flight SQL and
Arrow representations where they differ from the PostgreSQL core mapping.

## SQL clients

`psql` and JDBC/pgJDBC are mandatory test clients; `psycopg` is covered by the
protocol and integration tests. See the
[integration SQL test guide](../tests/integration_sql/README.md), the
[user guide](user-guide.md) and the [SQL reference](sql-reference.md).

## Arrow Flight SQL JDBC

DBeaver can also connect through the Apache Arrow Flight SQL JDBC driver
(`org.apache.arrow.driver.jdbc.ArrowFlightJdbcDriver`). Prepared statements,
Flight ingest and DML work through this path.

### JSON metadata limitation

Checked on 2026-12-25 against Arrow Java: the server returns JSON as Arrow
`extension<arrow.json>` and preserves `JSON` in DuckDB/catalog/Parquet, but the
Arrow Flight SQL JDBC driver reports the column as JDBC `VARCHAR`. DBeaver
consequently displays `varchar(65535)`.

This is an upstream driver mapping gap, not a server type downgrade:

- Arrow Java v20.0.0 (2026-11-21) includes `JsonType`/`JsonVector` from
  [PR #1303](https://github.com/apache/arrow-java/pull/1303), but that is
  vector-layer support; the PR does not add JSON JDBC metadata/accessors.
- The Flight SQL JDBC core still maps Arrow `Utf8` to
  `java.sql.Types.VARCHAR` in
  [`SqlTypes`](https://github.com/apache/arrow-java/blob/main/flight/flight-sql-jdbc-core/src/main/java/org/apache/arrow/driver/jdbc/utils/SqlTypes.java),
  and [`ConvertUtils`](https://github.com/apache/arrow-java/blob/main/flight/flight-sql-jdbc-core/src/main/java/org/apache/arrow/driver/jdbc/utils/ConvertUtils.java)
  special-cases only `UuidType`; `arrow.json` falls back to its `Utf8` storage
  type.
- UUID JDBC support is already merged ([PR #930](https://github.com/apache/arrow-java/pull/930));
  no equivalent JSON-specific JDBC PR or issue was found in the open tracker at
  the time of this check. General JDBC metadata work such as
  [`DatabaseMetaData.getTypeInfo` PR #1391](https://github.com/apache/arrow-java/pull/1391)
  does not change the JSON mapping.

Consequences and workaround:

- JSON values are still readable as strings through Arrow Flight SQL JDBC;
  server-side JSON storage, validation and Flight `arrow.json` remain intact.
- For DBeaver type discovery and JSON OID 114 / Python `dict` behavior, use the
  PostgreSQL Wire JDBC connection (or `psql`/`psycopg`) instead of Flight SQL.
- Do not rely on DBeaver's Flight SQL `varchar(65535)` label as a description
  of the MDTPDB column type.

## dbt

dbt Core connects through the standard `dbt-postgres` adapter. The checked
stack is `dbt-core 1.11.17` with `dbt-postgres 1.11.0`:

- `view`, `table` and generic data-test materializations run with the stock
  adapter;
- seeds, timestamp snapshots and incremental delete+insert/append models use
  the compatibility macros in [`examples/dbt`](../examples/dbt/README.md):
  permanent DML ends with `WAIT`, seed inserts wait for completion, snapshot
  update/insert are separate statements, and staging uses a catalog table
  instead of a session `TEMP` table;
- `incremental_strategy: merge` is aliased to full-row delete+insert (native
  `MERGE` is not implemented); partial-update merge configs are rejected;
- `microbatch` uses that merge alias per event-time batch and drops per-batch
  staging; check-strategy snapshots are not certified yet.

dbt opens transactions, but MDTPDB `BEGIN`/`COMMIT`/`ROLLBACK` are protocol
tags without ACID rollback. DDL and queued DML take effect immediately. See
[dbt support](dbt.md) for the checked surface, transaction boundaries and
server-side compatibility.

## SQLAlchemy

SQLAlchemy Core connects through the optional `mdtpdb-sqlalchemy` dialect,
which wraps SQLAlchemy's PostgreSQL `psycopg` dialect. The checked path uses
SQLAlchemy 2.1.10 and psycopg 3:

- schemas, tables, views and columns are reflected from MDTPDB metadata;
- parameterized `SELECT` statements use the PostgreSQL extended protocol;
- permanent `INSERT`, `UPDATE` and `DELETE` are compiled with `WAIT`, so a
  statement returns only after the queued mutation finishes; multi-row inserts
  are sent with `executemany`;
- primary-key, foreign-key, index, unique, check and comment metadata is empty
  because MDTPDB does not model those objects.

`BEGIN`, `COMMIT`, `ROLLBACK` and savepoint commands are accepted, but they do
not provide ACID isolation or rollback for permanent MDTPDB DML. `RETURNING` is
not supported. The dialect is scoped to SQLAlchemy Core; full ORM behavior is
not claimed. See [SQLAlchemy support](sqlalchemy.md) for the rationale,
checked type coverage, transaction boundaries and intentional non-goals.

## Superset

Apache Superset 6.1 uses the optional `mdtpdb-superset` SQLAlchemy 1.4
compatibility package. The checked path is:

- connection through the `mdtpdb` SQLAlchemy dialect and Superset's `mdtpdb`
  engine spec (shown as MDTPDB);
- schema and table listing, SQL Lab and `pg_backend_pid()`;
- table dataset creation with reflected columns and types;
- basic chart creation and chart data execution.

Superset 6.1 pins SQLAlchemy 1.4. The package is required because the stock
PostgreSQL dialect's identity/constraint reflection queries use functions and
types absent from MDTPDB. Constraint and index metadata is reported as empty.
Superset is a read/query UI; loading remains an Arrow Flight operation. See
[Superset support](superset.md) and the
[package README](../packages/mdtpdb-superset/README.md).

## Airflow

Apache Airflow 3.4.1 uses the optional `mdtpdb-airflow` package. The checked
path is:

- connection type `mdtpdb` backed by `MdtpdbFlightHook`;
- `MdtpdbFlightLoadOperator` reading a local Parquet, CSV or JSONL file and
  calling Arrow Flight `do_put`;
- `append` and `overwrite` Flight modes, optional `lz4`/`zstd` stream
  compression and an idempotent `request_id` derived from the DAG run, task,
  map index, source path and table.

Loading through Airflow does not use PostgreSQL DML. The target database must
exist, and Flight creates the table on first load. Flight does not provide
upsert/merge semantics. See [Airflow support](airflow.md) and the
[example project](../examples/airflow/README.md).

## Kafka

Apache Kafka 4.4.0 is used with Kafka Connect 4.4.0 and the optional
`mdtpdb-kafka-connect` sink. The checked path is:

- schemaful Kafka Connect values (JSON with `schemas.enable=true`, or
  Avro/Protobuf) converted to Arrow;
- batches written through Arrow Flight `do_put` in append mode;
- offset commit only after the Flight acknowledgement;
- default table = topic name, with optional `mdtpdb.table` override and
  `${topic}` substitution;
- stable request ids derived from target table and Kafka offsets.

Loading does not use PostgreSQL DML. Nested schemas are not supported in this
version. See [Kafka support](kafka.md), the
[example project](../examples/kafka/README.md), the
[10-million-record performance results](kafka-performance.md) and the
[reproduction scripts](../examples/kafka/perf/README.md).

## Spark

Apache Spark 3.5.10 with Scala 2.12 is used with the optional
`mdtpdb-spark` DataFrameWriter sink. The checked path is:

- `df.write.format("mdtpdb")` with `mdtpdb.table` and Flight connection options;
- append, overwrite, ErrorIfExists and Ignore modes;
- flat primitive and logical columns (boolean, integers, floating point,
  string, binary, date, timestamp, timestamp_ntz, decimal);
- task-local Arrow conversion and Flight `do_put` batches;
- stable request ids for retried Spark tasks.

Loading does not use PostgreSQL DML. Reading and Structured Streaming are not
supported in this version; use Spark JDBC for reads. See
[Spark support](spark.md), the
[example project](../examples/spark/README.md), the
[Spark ETL performance results](spark-performance.md) and the
[reproduction script](../examples/spark/perf/README.md).

## DBeaver

DBeaver is the tested GUI/SQL UI. Manual checks cover connection and catalog
metadata, DDL, the SQL editor, transactions and single-row data editing. See the
[user guide](user-guide.md#large-tables-in-dbeaver) for the tested behavior and
large-table guidance.

DBeaver's PostgreSQL DDL generator uses PostgreSQL internal array type names
(`_bool`, `_int4`, `_numeric`). MDTPDB accepts these in `CREATE TABLE` and
`CREATE TEMP TABLE` as aliases for `BOOLEAN[]`, `INTEGER[]`, `DECIMAL[]` and
other supported array types. DBeaver may drop element modifiers and extra
dimensions in generated DDL; use `mdp_get_ddl` for the exact catalog script.
For extended types, the PostgreSQL display types `mdp.union` and
`mdp.geometry` are generic: generated DDL can lose the union signature and
geometry CRS. Use `mdp_get_ddl` for those columns as well. The Flight SQL JDBC
driver exposes arrays only as generic `ARRAY`, so the same DBeaver array-DDL
limitation applies to that connection type.

## Power BI DirectQuery

Power BI Desktop connects through its built-in PostgreSQL connector. The basic
DirectQuery scenarios that have been checked are connection setup and Npgsql
type discovery, session setup (`DISCARD ...`), table loads, simple aggregations
and filters, and date extraction (`YEAR()` is sent as PostgreSQL `extract`).
The current manual checks were run with Power BI Desktop 2.161.851.0 (26.12).
See the [user guide](user-guide.md#power-bi-directquery-basic-compatibility)
for the basic compatibility note.

### Checked DAX functions

The manual Power BI DAX harness connects to the local Analysis Services
instance started by Power BI Desktop and runs a JSON manifest of `EVALUATE`
queries. The current report is
[`powerbi-dax-coverage.md`](powerbi-dax-coverage.md) (Russian:
[`ru/powerbi-dax-coverage.md`](ru/powerbi-dax-coverage.md)).

The current checked set is:

| Category | Checked functions |
| --- | --- |
| Aggregation | `SUM`, `AVERAGE`, `MIN`, `MAX`, `COUNTROWS`, `DISTINCTCOUNT`, `COUNT`, `COUNTA`, `SUMX`, `MAXX` |
| Math and trigonometry | `DIVIDE`, `ROUND`, `POWER`, `SQRT`, `INT`, `MOD`, `TRUNC`, `SIGN`, `ROUNDDOWN`, `ROUNDUP`, `ABS` |
| Date and time | `YEAR`, `MONTH`, `QUARTER`, `WEEKDAY`, `DAY`, `DATE`, `DATEDIFF`, `HOUR`, `MINUTE`, `SECOND`, `WEEKNUM`, `DATEVALUE` |
| Time intelligence | `DATEADD`, `TOTALYTD`, `SAMEPERIODLASTYEAR`, `PARALLELPERIOD` |
| Filter | `CALCULATE`, `FILTER`, `ALL`, `ALLEXCEPT`, `KEEPFILTERS`, `VALUES`, `DISTINCT`, `ALLSELECTED` |
| Table manipulation | `SUMMARIZE`, `SUMMARIZECOLUMNS`, `SELECTCOLUMNS`, `ADDCOLUMNS`, `TOPN` |
| Text | `UPPER`, `LEFT`, `LEN`, `CONCATENATE`, `CONTAINSSTRING`, `EXACT`, `LOWER`, `MID`, `RIGHT`, `TRIM` |
| Logical | `IF`, `AND`, `OR`, `NOT`, `SWITCH`, `ISBLANK` |
| Statistical | `STDEV.P`, `VAR.P` |

Case-level statuses in the report distinguish three categories:

- `PASS` — Power BI returned a result;
- `CLIENT-FOLD` — Power BI could not fold the expression and did not send SQL
  to MDTPDB (not an MDTPDB failure);
- `SERVER-FAIL` — the SQL reached MDTPDB and failed there.

The current client-fold cases are `DATEDIFF`, `CONTAINSSTRING`, `ROUNDDOWN`,
`HOUR`, `MINUTE`, `SECOND`, `WEEKNUM` and `DATEVALUE`.
