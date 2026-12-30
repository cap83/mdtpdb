# MDTPDB — Architecture

MDTPDB is an analytical database with a single writable primary and optional
asynchronous read-only catalog replicas. It exposes a PostgreSQL wire endpoint
for SQL clients and an Arrow Flight endpoint for data loading, queries and
administration. Table data is stored as parquet, query execution is delegated
to DuckDB, and a catalog defines tables, file manifests, partitions, users and
privileges. High availability is a manual-failover topology: catalog metadata
is replicated asynchronously, while parquet files come from a shared or
replicated filesystem.

This document describes the high-level architecture and the reasons behind its
main design choices. Detailed SQL behavior is in the SQL reference; durability
guarantees and known gaps are in the storage compatibility contract.

## Contents

- [1. System overview](#1-system-overview)
  - [1.1 Purpose and scope](#11-purpose-and-scope)
  - [1.2 Main interfaces](#12-main-interfaces)
  - [1.3 Key execution principles](#13-key-execution-principles)
  - [1.4 Non-goals before 1.0](#14-non-goals-before-10)
- [2. Component architecture](#2-component-architecture)
- [3. Process model and communication](#3-process-model-and-communication)
  - [3.1 Process topology](#31-process-topology)
  - [3.2 Communication channels](#32-communication-channels)
  - [3.3 Session lifecycle and reaper](#33-session-lifecycle-and-reaper)
- [4. Query execution](#4-query-execution)
  - [4.1 PostgreSQL frontend](#41-postgresql-frontend)
  - [4.2 Arrow Flight](#42-arrow-flight)
  - [4.3 SQL rewriting and authorization](#43-sql-rewriting-and-authorization)
  - [4.4 Result transport and backpressure](#44-result-transport-and-backpressure)
- [5. Data mutation architecture](#5-data-mutation-architecture)
  - [5.1 Write paths](#51-write-paths)
  - [5.2 Permanent DML pipeline](#52-permanent-dml-pipeline)
  - [5.3 Why permanent DML is asynchronous](#53-why-permanent-dml-is-asynchronous)
  - [5.4 Single-row INSERT and bulk loading](#54-single-row-insert-and-bulk-loading)
  - [5.5 UPDATE and DELETE cost](#55-update-and-delete-cost)
  - [5.6 Compaction and write coordination](#56-compaction-and-write-coordination)
  - [5.7 Data-worker supervision and limits](#57-data-worker-supervision-and-limits)
- [6. Catalog and metadata](#6-catalog-and-metadata)
  - [6.1 Catalog model and ownership](#61-catalog-model-and-ownership)
  - [6.2 Snapshots and metadata service](#62-snapshots-and-metadata-service)
  - [6.3 Catalog mutation path](#63-catalog-mutation-path)
  - [6.4 Replication, read-only replicas and manual failover](#64-replication-read-only-replicas-and-manual-failover)
- [7. Storage architecture](#7-storage-architecture)
  - [7.1 Managed tables and manifests](#71-managed-tables-and-manifests)
  - [7.2 Why parquet folders instead of DuckDB tables](#72-why-parquet-folders-instead-of-duckdb-tables)
  - [7.3 Partitioning and retention](#73-partitioning-and-retention)
  - [7.4 Recovery and garbage collection](#74-recovery-and-garbage-collection)
  - [7.5 Planned extension: richer table model](#75-planned-extension-richer-table-model)
- [8. Resource management and observability](#8-resource-management-and-observability)
  - [8.1 Resource model](#81-resource-model)
  - [8.2 Query progress](#82-query-progress)
  - [8.3 Cancellation](#83-cancellation)
  - [8.4 Observability](#84-observability)
- [9. Security model](#9-security-model)
  - [9.1 Authentication](#91-authentication)
  - [9.2 Authorization](#92-authorization)
  - [9.3 Process and filesystem boundaries](#93-process-and-filesystem-boundaries)
- [10. Invariants and limitations](#10-invariants-and-limitations)
  - [10.1 Guarantees](#101-guarantees)
  - [10.2 Non-guarantees](#102-non-guarantees)
  - [10.3 Rejected or forbidden operations](#103-rejected-or-forbidden-operations)
- [11. Architecture decisions](#11-architecture-decisions)
  - [Related documents](#related-documents)

## 1. System overview

### 1.1 Purpose and scope

MDTPDB is an analytical DBMS with a PostgreSQL interface for users and an
extensible Arrow Flight interface for data loading, service operations and
API-driven automation. Storage is based on parquet, and DuckDB is the query
engine. The project aims to bring the benefits of columnar storage and
analytical processing to PostgreSQL users while keeping the familiar tooling
and adding new SQL capabilities from DuckDB.

### 1.2 Main interfaces

| Interface | Direction | Purpose |
|---|---|---|
| PostgreSQL wire | Client to PostgreSQL frontend | Authentication, SQL, catalog DDL, permanent DML, query results and compatibility commands. |
| Arrow Flight | Client to Flight gateway | Session login, SQL queries, ingestion, health, compaction, backup and administrative actions; on a primary it also serves the authenticated catalog replication action. |
| Parquet folders and manifests | Server and filesystem | Durable table data; visibility is defined by catalog manifests. |
| Catalog database | Catalog service process and filesystem | Durable catalog state; one writer in the catalog service process. |

### 1.3 Key execution principles

Each client connection gets its own analytical session, and each session is
served by a **separate worker process with its own DuckDB instance**. The
coordinator process remains the control plane and owns sessions, DML execution
and worker-pool supervision, and the coordinator RPC. The catalog service owns
the DML WAL and per-table write queue inside its process. The catalog service is
a separate process and the only writer of catalog state; the coordinator keeps a
read-only mirror of committed catalog changes. Heavy DML, ingestion, compaction
planning/GC and compaction merge work runs in child processes; those workers
never open the catalog database.
This separation is deliberate:

- SQL is supplied by users, and statement cost is not inherently bounded: a
  single query can produce a pathological plan, for example a cross join over
  billion-row tables. The worker process is the containment boundary: the
  coordinator can cancel that query or terminate the worker without affecting other
  sessions or the control plane. Cancellation cooperatively interrupts DuckDB;
  killing the worker is the fallback for a stuck process.
- Idle sessions can be stopped after a timeout, releasing their process memory
  even if DuckDB's internal memory accounting is not sufficient on its own.
- The operating system exposes per-process I/O, CPU and memory counters, which
  are used for session and query monitoring.
- The process boundary is the basis for per-process limits, an aggregate
  child-cgroup memory cap on Linux when configured, and the coordinator-wide
  admission queue; memory-weighted admission reservations remain future work.

`workers.process_memory_mb` (default 0, disabled) optionally sets a per-process
memory cap for execution workers (DML, ingestion, compaction merge and SQL
session workers): a Windows Job Object or, on Linux, a cgroup v2 leaf when
`workers.cgroup_root` points to a delegated cgroup v2 directory. On Linux,
`workers.cgroup_memory_mb` (default 0) additionally creates a shared parent
cgroup with `memory.max` containing all child leaf groups. If the configured
cgroup cannot be used, the process still runs under the parent-death watchdog
and the failure is logged. `sessions.max_active_operations` adds a shared
count-based admission queue for heavy operations. DML workers, the compaction
merge worker and sessions also have DuckDB memory/thread limits. The session
lifecycle and reaper are described in section 3; resource limits and
observability are in section 8.

### 1.4 Non-goals before 1.0

The following are non-goals for the planned architecture before 1.0; they may
be revisited after 1.0.

- It is not an OLTP engine or a replacement for PostgreSQL as a transactional
  system of record.
- It is not a distributed multi-node warehouse. It supports a single writable
  primary and asynchronous read-only catalog replicas with manual promotion;
  it does not provide multi-master writes, quorum, synchronous replication,
  automatic failover or distributed transactions.
- It does not provide global multi-statement transactions across parquet
  tables. PostgreSQL transaction commands are accepted for client
  compatibility only.
- It is not designed to be the only copy of critical data; an OLAP store needs
  source data or backups for recovery. Current limitations are detailed in
  section 10.

## 2. Component architecture

```text
PostgreSQL clients ─► PostgreSQL gateway process ─► internal Flight client
Flight clients ─────► Flight gateway process
                              │  gateway RPC / flight session RPC
                              ▼
                    ┌──────────────────── coordinator process ────────────────────┐
                    │ gateway RPC, flight session RPC, Flight session service    │
                    │ session manager, DML execution, merge worker supervision   │
                    │ catalog RPC client, read-only catalog mirror               │
                    └───────┬───────────────┬───────────────┬──────────────┬──────┘
                            │               │               │              │
                            ▼               ▼               ▼              ▼
                   catalog service     metadata service   session workers   data workers
                   (DuckDB catalog)    (published read     (per session)     (DML pool,
                                        model)                               ingestion pool,
                                                                             compaction merge)
```

The coordinator box groups coordination responsibilities. PostgreSQL and Arrow
Flight protocol handling run in separate gateway processes; the catalog service,
metadata service, session workers, compaction maintenance service and data
workers are separate processes. The catalog service hosts the DML WAL/queue
scheduler and asks the coordinator to execute accepted jobs. The catalog service
is the only process that opens the catalog database and the only process that
publishes catalog changes to the metadata service. A read-only replica runs the
same local process topology, but its writable catalog path is disabled, it
serves reads, and a pull worker in the coordinator applies catalog change sets
from the primary.

| Component | Execution location | Responsibility |
|---|---|---|
| PostgreSQL frontend | PostgreSQL gateway process | PostgreSQL wire protocol, authentication handshake through the coordinator RPC, catalog/system-query dispatch, transaction/DML compatibility, and streaming results; opens Flight sessions against the Flight gateway; restarted by the coordinator after an unexpected exit. |
| Gateway RPC | coordinator process | JSON/Arrow request/reply surface for gateway metadata snapshots, authentication, system queries, DML submission and session/catalog administration; it also serves compaction maintenance with merge, DML-pending and mirror-refresh operations. |
| DML execution RPC | coordinator process | Dedicated JSON/Arrow endpoint pool used by the write scheduler for DML execution callbacks, so a WAIT call holding a gateway endpoint cannot starve the callback that completes it. |
| Flight server | Flight gateway process (supervised) | Arrow Flight protocol adapter: query, do_put, ticket streaming and action transport. It delegates session, query and ingestion semantics to the coordinator Flight session service; restarted by the coordinator after an unexpected exit. |
| Flight session RPC | coordinator process | JSON/Arrow control surface used by the Flight gateway for login/actions, query start, pending result tickets and ingestion stream begin/finish/abort. |
| Flight session service | coordinator process | Owns session creation, action semantics, query tickets and ingestion stream leases; enforces authentication, password-change and session limits before creating a session worker. |
| Session manager | coordinator process | Owns the session registry and tokens, enforces the session limit, tracks pending result tickets and assigns per-query resources. |
| Session reaper | coordinator process (background thread) | Suspends idle session workers after the configured timeout and removes stale session directories. |
| Session worker | child process | Owns a session-local DuckDB engine, resolves catalog metadata, rewrites SQL, executes queries and streams Arrow batches. |
| Catalog service | separate process (supervised) | Owns the metadata catalog and its DuckDB database; performs DDL, manifest changes, partitions and move recovery; hosts the DML WAL/per-table queue scheduler; restarted by the coordinator after an unexpected exit. |
| Metadata service | separate process (supervised) | Maintains a versioned metadata read model, applies committed catalog change sets, persists its last snapshot/version and answers per-query metadata subsets over its resolve channel; restarted by the coordinator after an unexpected exit. |
| Catalog mirror | coordinator process | Keeps a read-only snapshot for system views, DML parsing and compaction; applies committed change-log sets and never opens the catalog DB. |
| Catalog metadata publisher | catalog service process | Publishes baseline/incremental catalog changes to the metadata service from the committed change log. |
| Replication service | coordinator process (primary) | Validates the replication token and serves the primary identity and committed catalog change sets over the normal Flight action `mdtpdb_replication`; supports long-poll requests. |
| Replica worker | coordinator process (replica) | Pulls identity and change sets from the configured `primary_url`, validates cluster/epoch/version, verifies referenced files, and applies each exact next catalog version through the catalog service; records local state and lag. |
| Replication state store | local file beside the node's metadata DB | Persists `cluster_id`, `node_id`, `role`, `epoch` and promotion state for this node. It is node-local and is not part of the metadata backup. |
| Read-only policy guard | coordinator/server | Rejects persistent writes and mutating operations with SQLSTATE `25006`; a replica role forces this mode regardless of `read_only: false`. |
| Write scheduler | catalog service process (background threads and dedicated RPC endpoints) | Owns the durable DML WAL, per-table ordering and bounded queue, batch coalescing and WAL recovery; asks the coordinator to execute queued jobs through the coordinator RPC. |
| DML execution | coordinator process | Validates permanent DML, submits jobs to the write scheduler, executes queued jobs through the DML worker pool, takes partition leases and commits manifests. |
| DML worker pool | child processes (`dml.max_parallel_workers`) | Evaluates permanent INSERT/UPDATE/DELETE and writes prepared parquet files; does not open the catalog. |
| Ingestion worker pool | child processes (`ingestion.worker_processes`) | Receives Arrow batches directly from the Flight gateway, writes prepared parquet; each worker is supervised and leased for one upload, while the coordinator prepares the target and commits the manifest. |
| Compaction maintenance service | separate process (background thread, supervised) | Plans merge batches, checks DML deferral through the coordinator, takes partition leases, applies manifest CAS and performs post-commit GC; keeps its own read-only mirror and is restarted after an unexpected exit. |
| Compaction merge worker | child process | Runs the DuckDB COPY and fsync for one merge batch; does not open the catalog. |
| Worker supervision | coordinator process | Replaces failed catalog/metadata services, DML, ingestion and compaction merge workers and PostgreSQL/Flight gateway processes, and stops child processes when the coordinator dies. |
| Observability | coordinator process | Session state, progress, counters, system views and metrics. |
| Storage | filesystem | Catalog database, parquet data, table manifests, DML WAL, session DuckDB files and recovery state. |

The coordinator process is the control plane. Session and data workers never
write catalog metadata or talk to each other directly; shared data coordination
goes through the coordinator, while metadata changes are owned by the catalog
service and reflected to workers through the metadata service.

## 3. Process model and communication

### 3.1 Process topology

MDTPDB runs one coordinator process, one PostgreSQL gateway process, one
catalog-service process, one metadata-service process, one session worker
process per logical session, a DML worker pool, an ingestion worker pool, one
compaction maintenance process and one compaction merge worker. The catalog
service owns the metadata catalog, its DuckDB connection and the DML WAL/queue
scheduler; the coordinator keeps a read-only mirror, leases and manifest
commits, the gateway RPC, DML execution, and starts or stops the gateway and
workers. The PostgreSQL gateway owns only protocol handling and
configuration; it reaches control operations through the gateway RPC. Data
workers receive work through explicit request/reply protocols and write only
prepared staging/merged files; they never open the catalog. The metadata
service is a separate read-only snapshot service; session workers execute SQL.
In a primary/read-replica deployment each node runs this stack independently;
only the primary has writer services enabled, and replicas pull catalog metadata
from the primary while reading data from the shared or replicated data roots.

Ownership is split: the catalog service is the only catalog writer, the
metadata service is a published view of that state for sessions, and session
workers consume query-specific subsets. The metadata service never needs a
mutable reference to the catalog or a writer connection to the catalog
database. It receives a baseline snapshot and then ordered committed change
sets, and returns only the part needed by one query. Publication/control and
query resolution use separate channels, so applying a new catalog version does
not block a metadata resolve. A worker has no direct channel to another worker.

### 3.2 Communication channels

| Link | Transport | Purpose |
|---|---|---|
| PostgreSQL client → PostgreSQL gateway | PostgreSQL wire | Authentication, SQL, transaction and DML commands, result streaming. |
| PostgreSQL gateway → Flight gateway | Internal Arrow Flight client over loopback | Sends ordinary queries to the session layer and receives Arrow streams. |
| PostgreSQL gateway ↔ coordinator gateway RPC | ZeroMQ request/reply with JSON/Arrow values | Metadata version/snapshot, authentication, system queries, DML submission, catalog and session administration. |
| Coordinator ↔ catalog write scheduler RPC | ZeroMQ request/reply with JSON/Arrow values | Submit DML, read queue snapshots/pending state and reset the WAL; the scheduler owns WAL recovery and per-table ordering inside the catalog service. |
| Catalog write scheduler ↔ coordinator DML execution RPC | ZeroMQ request/reply with JSON/Arrow values | Execute recovered or accepted DML jobs and INSERT batches through the coordinator DmlExecutor on a dedicated endpoint pool. |
| Compaction maintenance ↔ coordinator gateway RPC | ZeroMQ request/reply with JSON/Arrow values | Request merge batches, read DML pending state and refresh the coordinator mirror after catalog commits. |
| Compaction maintenance ↔ catalog service | ZeroMQ catalog RPC | Load mirror/change log, take partition leases, apply compaction/prune operations and commit manifests. |
| Flight client → Flight gateway | Arrow Flight | Session login, queries, ingestion, health, compaction, backup and cancellation. |
| Replica coordinator → primary Flight gateway | Arrow Flight action `mdtpdb_replication` (`grpc://` or `grpc+tls://`) | Token-authenticated `identity` / `changes` requests with `after`, `limit` and `wait_ms`; long-poll catalog metadata changes. Data files are not transferred here. |
| Flight gateway ↔ coordinator Flight session RPC | ZeroMQ request/reply with JSON/Arrow values | Resolve session tokens, run login/actions, start query tickets and begin/finish/abort ingestion streams. |
| Flight gateway ↔ session worker shared memory | Named shared-memory slots referenced by slot indices from the Flight session RPC | Read query result batches directly from the session worker and acknowledge released slots. |
| Flight gateway ↔ ingestion worker pool | Direct ZeroMQ request/reply with binary Arrow IPC batches | Stream an upload into the leased ingestion worker; the worker writes prepared parquet without coordinator payload relay. |
| Coordinator ↔ catalog service | ZeroMQ request/reply with typed commands, paths and Arrow snapshots | Execute catalog operations and fetch committed change sets for the read-only mirror. |
| Coordinator → metadata service | ZeroMQ request/reply with typed JSON over the control channel | Publish a baseline snapshot or an ordered catalog change set; restartable client reconnects to the stable endpoint. |
| Session workers → metadata service | ZeroMQ request/reply with typed JSON over the resolve channel | Resolve a query-specific metadata subset and reconnect after a metadata-service restart. |
| Coordinator ↔ session worker | ZeroMQ command/reply channels with typed JSON frames, shared-memory Arrow slots and shared status values | Send SQL, receive Arrow batches, propagate cancellation, limits and progress. |
| Coordinator ↔ DML worker pool | ZeroMQ request/reply with metadata snapshots | Execute INSERT/UPDATE/DELETE jobs and receive prepared/staged files. |
| Coordinator ↔ ingestion worker pool | In-process lease and supervision only | Lease/release one supervised ingestion worker per upload and replace failed workers; Arrow payloads are not relayed through the coordinator. |
| Coordinator ↔ compaction merge worker | ZeroMQ request/reply | Run one merge batch and return the merged file name. |
| Data workers ↔ storage | Filesystem | Write prepared, staged and merged parquet files; manifest changes stay with the coordinator. |
| Worker → coordinator parent watchdog | multiprocessing parent liveness | Child processes exit when the coordinator disappears. |
| Catalog service ↔ metadata DB | DuckDB connection | Transactional reads and writes of catalog tables. |
| Coordinator ↔ storage | Filesystem | Parquet files, manifests, WAL, catalog database and session databases. |

All cross-process control messages use typed JSON payloads or the shared
JSON/Arrow codec; `pickle` is not used across process boundaries. Bulk Arrow
data uses shared memory, direct worker RPC or binary Arrow IPC, not the control
codec.

### 3.3 Session lifecycle and reaper

The coordinator keeps a session registry and a worker handle. A session is created
by Flight `login` or lazily by the first non-catalog query of a PostgreSQL
connection. A new session allocates its own DuckDB file.

An idle session can be suspended: the coordinator stops the child process while
preserving the session record and DuckDB file. The next query starts a new
child for the same session. On disconnect or server shutdown, the session is
closed and its temporary database is removed.

The session reaper is a background thread in the coordinator. It does not execute
queries and does not hold a catalog write lock. Its job is to keep session
resources bounded:

- it periodically scans registered workers and stops a child process whose
  session is idle longer than `sessions.idle_timeout_seconds`;
- it removes session directories that are no longer referenced by a live
  session after a grace period;
- on server startup, stale session storage is removed before workers are
  created. Session DuckDB files and DuckDB spill live below `temp_root/sessions`;
  background DML and compaction spill directories live below `temp_root/workers`.

Stopping an idle worker releases its process memory and shared-memory segment.
It is not a query cancellation mechanism: an active query is not stopped by
the reaper. A stuck or excessively long active session must be cancelled or
terminated through the administrative cancel/kill path.

## 4. Query execution

<a id="query-path"></a>

### 4.1 PostgreSQL frontend

The PostgreSQL frontend runs in its own gateway process and is intentionally
not a query engine. It handles the PostgreSQL protocol and decides which side
owns each statement:

- authentication and connection/session metadata, using coordinator
  authentication and user administration through the gateway RPC;
- catalog DDL and catalog administration through the coordinator gateway RPC,
  which forwards to the catalog service process;
- `mdp.*` system views and PostgreSQL catalog emulation (`pg_catalog`,
  `information_schema`) from a coordinator snapshot fetched through the gateway
  RPC and cached by catalog version;
- transaction commands accepted for client compatibility;
- permanent `INSERT`/`UPDATE`/`DELETE` through the write scheduler and DML
  worker processes;
- ordinary analytical queries, which open a Flight session against the
  Flight gateway process.

The gateway owns no catalog connection, DML scheduler, session registry or data
worker. Catalog commands do not go through Flight and do not start a DuckDB
session query. When a PostgreSQL connection needs data execution, it opens a
Flight session lazily. The connection then uses that session for its queries.
One logical session is one worker process.

A regular query is executed along this path:

```text
PostgreSQL client
  -> PostgreSQL gateway process
  -> Flight gateway process
  -> coordinator Flight session service
  -> session worker
       -> resolve metadata snapshot for this SQL
       -> rewrite catalog tables/views into parquet reads
       -> execute in DuckDB
       -> Arrow batches through shared-memory slots
  -> Flight stream
  -> PostgreSQL gateway process
  -> PostgreSQL client
```

The PostgreSQL gateway forwards the Arrow stream rather than materializing the
whole result. This keeps large result sets streaming and lets the same session
execution path serve both PostgreSQL and Arrow Flight clients. If the gateway
child exits unexpectedly, the coordinator restarts it; existing client
connections drop, while session workers remain governed by the Flight session
manager and reaper.

### 4.2 Arrow Flight

A Flight client creates a session with `login`, then sends SQL through the
Flight query API. The server returns the schema and a ticket; result batches
are consumed from the ticket. Queries use the same session metadata resolution,
SQL rewrite and DuckDB execution as PostgreSQL queries. Session tokens are
attached to subsequent Flight calls. The coordinator owns the session registry
and token validation in its session manager; the Flight protocol server resolves
sessions through that manager rather than owning session state itself. The
Flight protocol adapter is separate from the coordinator's Flight session
service: the adapter owns the wire API and streaming, while the service owns
login/action/query/ingestion semantics and tickets. The adapter runs in a
supervised Flight gateway process; it reaches the coordinator through the Flight
session RPC and keeps no session state, results or ingestion buffers. A gateway
restart drops public Flight streams, while coordinator-owned session workers
and pending tickets remain governed by the session manager and reaper. Control
calls use the Flight session RPC; query result batches are read directly from
session-worker shared memory by the gateway, and ingestion batches are streamed
by the gateway directly to a leased ingestion worker.

Flight also carries operations that are not SQL: data ingestion, health,
manual compaction, metadata backup, cancellation, session termination and
administrative actions. It additionally exposes the standard Arrow Flight SQL
layer (metadata, query/update, prepared statements, sessions and bulk ingest).

Catalog DDL, CTAS and permanent DML from both PostgreSQL and Flight SQL go
through the protocol-neutral `SqlCommandDispatcher`. Protocol adapters keep
only their wire format, error mapping and protocol-specific compatibility
(PostgreSQL system views, roles, settings and command tags). Flight SQL
transactions/savepoints and Substrait plans are not supported.

The typed `mdtpdb.flight` API exposes Arrow-returning discovery and session
state plus typed mutations for session resources, users, roles, settings,
compatibility info and administrative operations. `mdp.*` system views are
routed to the coordinator system-query engine for both Flight SQL and the
legacy Flight query path.

### 4.3 SQL rewriting and authorization

The SQL received by a session worker is ordinary DuckDB SQL. Before execution,
the worker parses it and rewrites catalog references:

- a managed table becomes a read of its parquet location and manifest files;
- a view is expanded and its underlying catalog tables are rewritten;
- session-local temporary tables are left as DuckDB tables;
- RANGE/LIST partition metadata is used for static partition pruning;
- privileges are checked against the metadata snapshot.

The rewriter also limits the accepted statement surface. File readers such as
`read_parquet` and `read_csv`, dynamic SQL helpers, scan/attach functions and
other ways to bypass the catalog are rejected. The intention is not to expose
a general DuckDB file API to clients. File access is mediated by catalog
objects, permissions and manifests.

This boundary is also why session workers can execute queries independently:
the coordinator does not need to inspect or rewrite every query at execution time,
while the worker still cannot read arbitrary files. Catalog DDL is handled
earlier by the coordinator and is not part of the session rewrite surface.

### 4.4 Result transport and backpressure

Large results are never copied through Python objects one row at a time. The
worker writes Arrow IPC batches into fixed slots of a shared-memory segment.
The coordinator hands out slot indices over the session RPC, returns released
slots to the free-slot queue, and does not carry result payloads. The Flight
gateway reads the batch bytes directly from shared memory and passes the stream
onward to Flight or PostgreSQL. The free-slot queue applies backpressure, so a
slow client does not force unlimited buffering inside the coordinator.

The gateway passes the stream through the protocol layer as Arrow batches. The
PostgreSQL path normalizes types and aligns buffers for the PostgreSQL/Arrow
transport; the Flight path keeps the Arrow representation.

## 5. Data mutation architecture

### 5.1 Write paths

There are three write paths:

| Path | Owner | Behavior |
|---|---|---|
| Arrow Flight ingestion (`do_put`) | Flight gateway plus leased ingestion worker | The coordinator prepares the target and leases a worker; the gateway streams Arrow batches directly to that worker, which writes the prepared parquet file; for partitioned tables the worker groups rows and writes per-partition staged files, and the catalog service commits partition manifests/registration atomically. |
| Permanent DML | Coordinator plus DML worker pool | The coordinator parses and validates `INSERT`/`UPDATE`/`DELETE`, records the job in the WAL, queues it per table, takes leases and commits manifests. DML workers rewrite or create parquet files and stage partitioned INSERT groups; the catalog service commits partition changes atomically. |
| `CREATE TABLE ... AS SELECT` / `CREATE OR REPLACE TABLE ... AS SELECT` | Coordinator plus session | The session writes the query result to a staging parquet file; the coordinator promotes the file and updates the table manifest. |

Permanent DML is covered in the rest of this section. DML on session-local
temporary tables is native DuckDB work inside the session and does not use
the durable DML queue.

### 5.2 Permanent DML pipeline

For permanent managed tables, the PostgreSQL gateway sends the statement to the
coordinator gateway RPC. The coordinator parses and validates it and owns
leases and manifest commits; the catalog-hosted write scheduler owns WAL,
per-table ordering and queueing; the heavy file work is delegated to the DML
worker pool. The path is:

1. The coordinator validates the statement, its target, privileges and
   statement shape and submits a typed DML job to the write scheduler.
2. The catalog-hosted write scheduler appends the job to the binary DML WAL
   before the client receives a successful enqueue response.
3. The job enters the scheduler's bounded in-memory queue. One ordered
   dispatcher per table schedules jobs; different tables may proceed in
   parallel. Consecutive INSERT jobs may be coalesced to avoid producing many
   tiny parquet files.
4. The scheduler asks the coordinator gateway RPC to execute the job. The
   coordinator lends a DML worker process, sends the metadata snapshot and job
   and receives prepared or staged parquet files. The worker never opens the
   catalog.
5. The coordinator revalidates table/partition leases, commits the manifest
   change through the catalog and publishes the new snapshot. On failure the
   worker is discarded and a replacement may be created for later work. The
   scheduler records completion in the WAL. The coordinator does not open a
   DuckDB data connection or read/write parquet for permanent DML; if the
   worker path is unavailable the job fails instead of falling back to
   coordinator execution.
6. The operation status is visible in `mdp.dml_queue` through the scheduler.
   The client receives an operation id when the job is queued; an optional
   `WAIT` waits for that job to finish. DML execution callbacks use a dedicated
   coordinator RPC endpoint pool, so a gateway call blocked on `WAIT` cannot
   starve the callback that completes the same job.

DML on session-local temporary tables is regular DuckDB work. It is
synchronous, uses the session's DuckDB file and may use native `RETURNING` and
other session-local behavior; it never enters the catalog, WAL or DML queue.

### 5.3 Why permanent DML is asynchronous

The asynchronous contract follows from how the data is stored and owned:

- **Parquet files are immutable.** `UPDATE` and `DELETE` rewrite affected
  files; `INSERT` creates files and may later be compacted. The amount of work
  depends on the data volume and can be much longer than a row lookup.
- **Shared data has one writer.** The coordinator must serialize manifest changes
  per table and coordinate them with compaction, retention and partition
  leases. Running permanent DML inside a read-only session worker would
  duplicate that coordination and create multi-writer races.
- **Backpressure and ordering are explicit.** A bounded queue limits how much
  accepted work can accumulate; per-table workers preserve order while
  independent tables can use parallelism.
- **A client connection should not be held by a background rewrite.** A
  PostgreSQL client receives a durable `queued` acknowledgement and can keep
  working with the connection. `WAIT` opts into synchronous behavior when the
  client wants it.
- **Accepted work must survive restart.** The WAL records jobs before they are
  acknowledged; startup replays unfinished work instead of losing a job that
  was already accepted.
- **Reads should not wait for writes.** Sessions continue using published
  snapshots while the coordinator prepares and commits a new manifest. Data becomes
  visible at the manifest commit, not at enqueue time.

Permanent DML has per-table ordering, not a global multi-statement transaction:
each job is an independent unit.

### 5.4 Single-row INSERT and bulk loading

A single-row `INSERT` is the least efficient way to load permanent data. Each
statement becomes a separate DML job; unless it is coalesced, it produces a
separate tiny parquet file. Many small files:

- add file-open and manifest overhead and sharply degrade scan performance;
- produce small row groups where parquet columnar compression and dictionary
  encodings lose most of their benefit;
- create extra work for compaction, which later has to merge those files.

The current queue tries to mitigate bursts of small INSERTs. For one table it
collects consecutive INSERT jobs into a batch, up to `insert_batch_jobs`
(default 64) within an `insert_batch_wait_ms` window (default 250 ms), and the
batch executor writes the combined rows into one parquet file. Only
consecutive INSERTs for the same table participate; UPDATE/DELETE on that
table breaks the batch, while another table is handled by its own ordered
worker. This improves bursts of small changes, but it does not turn
row-at-a-time loading into a bulk-load strategy.

Use Arrow Flight for bulk ingestion, or multi-row `INSERT ... SELECT` for
moderate batches. Single-row INSERT is acceptable only for genuinely small
changes. The DML queue is not an ingestion fast path.

For unpartitioned tables, the permanent single-job `INSERT` path writes its
parquet directly with DuckDB `COPY` from a lazy view that casts the INSERT
source to the target schema. It does not materialize an intermediate DuckDB
table or an Arrow result. Coalesced multi-job batches still share one temporary
DuckDB table so that each job's row count is known, and then write the same
direct `COPY` file. Partitioned inserts route rows through a catalog-derived SQL
condition and use `COPY ... PARTITION_BY` into staging before the catalog
commit; the source is a lazy view when the operation is a single job with
existing partitions, while RANGE auto-creation and coalesced batches may first
materialize one temporary table. The DML worker's `threads` and `memory_limit`
remain governed by `dml.worker_threads` and `dml.worker_memory_mb`.

### 5.5 UPDATE and DELETE cost

Permanent `UPDATE` and `DELETE` are not in-place row operations. They must read
the affected parquet files, rewrite them and publish a new manifest. The cost
therefore scales with the amount of affected data and can be very long for a
large table or many partitions. Rewritten files are written directly with
DuckDB `COPY` into the per-operation staging area; the catalog commit then
replaces the affected partition/file manifests. Such a job can also hold up
later jobs for the same table. Plan large UPDATE/DELETE operations as explicit
maintenance work and track their progress and queue position through
`mdp.dml_queue`.

### 5.6 Compaction and write coordination

The background compaction maintenance service and manual compaction action plan
merges of small parquet files, commit the new manifest and remove old files only
after the configured grace period. Compaction works per table or per active
partition and uses manifest CAS so concurrent writers are preserved. The
maintenance service keeps its own read-only catalog mirror, takes partition
leases, commits through the catalog service and refreshes the coordinator mirror
after each commit. It asks the coordinator RPC to run each merge batch and read
DML deferral state; the heavy COPY and fsync run in the supervised compaction
merge worker owned by the coordinator. Partition lifecycle and leases are
described in section 7.3.

### 5.7 Data-worker supervision and limits

Data workers are separate processes with explicit request/reply protocols. They
never receive a catalog connection; the coordinator sends a metadata snapshot,
work description and destination paths, then validates leases and commits the
manifest itself.

- The DML worker pool has `dml.max_parallel_workers` processes and replaces a
  dead worker on its next request. Each worker RPC has an optional deadline:
  `dml.worker_timeout_seconds` / `MDTPDB_DML_WORKER_TIMEOUT_SECONDS` defaults to
  24 hours; `0` disables the deadline. A timed-out worker is terminated and
  its staging files are removed without a manifest commit.
- UPDATE/DELETE use an optional file-level predicate prefilter:
  `dml.file_prefilter` / `MDTPDB_DML_FILE_PREFILTER` is enabled by default and
  can be disabled with `false`. For partitioned tables the prefilter runs only
  inside partitions already selected by partition pruning. Files matching the
  predicate are then rewritten by the existing per-file DML pass; if the
  prefilter query cannot be built for a statement, the worker falls back to
  the full per-file scan.
- The ingestion worker pool has `ingestion.worker_processes` processes (default
  2). Each is leased to one gateway upload and receives Arrow batches directly
  from that gateway; it writes only the prepared parquet path. Each worker is
  supervised and replaced after a failed stream.
- The compaction merge worker runs a single merge batch and is supervised the
  same way. Compaction planning/GC runs in a separate maintenance process; the
  coordinator supervises the merge worker and serves its RPC requests.
- All worker processes start a parent-death watchdog and exit if the coordinator
  disappears. On Windows they are additionally attached to Job Objects with
  `KILL_ON_JOB_CLOSE`; on Linux, with `workers.cgroup_root` configured they are
  attached to leaf cgroups and killed via `cgroup.kill`. In both cases the
  operating system contains the worker tree if the coordinator process dies
  abruptly; without a usable cgroup the watchdog remains the fallback.
- DML workers and the compaction merge worker receive per-worker DuckDB
  `memory_limit`/`threads` settings. These are portable engine-level limits.
  `workers.process_memory_mb` adds an OS per-process cap for execution workers
  on Windows Job Objects and, on Linux, in cgroup leaves; on Linux
  `workers.cgroup_memory_mb` caps the shared parent cgroup containing all child
  leaves. `sessions.max_active_operations` adds a count-based admission queue
  shared by sessions and workers; memory-weighted reservations remain future
  work.

## 6. Catalog and metadata

### 6.1 Catalog model and ownership

The catalog is the source of truth for the logical database: databases,
schemas, tables, views, columns, partitions, owners, roles and grants. It is
stored in a DuckDB catalog database owned by the catalog service process. The
in-memory metadata catalog is the working state; the DuckDB transaction makes
changes durable.

The catalog write lock serializes DDL, manifest updates, partition changes and
other catalog mutations inside the catalog service process. Session workers
read published snapshots, while the coordinator keeps a read-only mirror of the
committed catalog and never opens the catalog database.

Normal catalog writes do not reload the whole catalog. They update the
in-memory metadata catalog inside the catalog process, save only dirty/deleted
objects, then publish. `repository.load()` is used at catalog-process startup
and for explicit refresh/admin paths, not on every DDL.

### 6.2 Snapshots and metadata service

The metadata service holds a versioned, session-facing read model of the
catalog. After a baseline snapshot it applies ordered committed change sets from
the catalog change log; if an applied version is invalid, the previous snapshot
remains in place. For each query, the service builds a small subset:

- tables and views referenced by the SQL, including view dependencies;
- the user, roles and relevant grants;
- default privileges needed for authorization;
- partition policy and column/type information used by the rewriter.

The service does not try to keep a copy of the full catalog in every session
process. This keeps worker startup and per-query metadata small and gives the
SQL rewriter a consistent snapshot for one statement. A snapshot version
identifies the published state; catalog changes do not mutate a snapshot that
a query has already resolved.

It is a published read model rather than an on-demand cache: the catalog
service publishes new snapshots after catalog commits, the service has no
catalog database connection and does not populate itself lazily on a miss or
evict snapshots. A metadata resolve reads the last published snapshot; it is not
a cache fill from the source database.

The metadata service process is supervised and binds stable resolve/control
endpoints. Its last applied snapshot and version are persisted; after a restart
the service reloads that state, and clients reconnect to the same endpoints.
If publication was interrupted, the catalog publisher publishes a fresh
baseline on its next attempt instead of leaving the read model stale.

### 6.3 Catalog mutation path

The catalog service runs in a separate supervised process with a stable RPC
endpoint; the coordinator calls it over RPC and maintains a read-only mirror of
committed changes. If the process exits unexpectedly, the coordinator restarts
it on the same endpoint, refreshes its mirror and reattaches the DML scheduler;
the new catalog process reopens the durable catalog, republishes the metadata
baseline and recovers the DML WAL. A DDL operation:

1. validates names, privileges, ownership and object state in the catalog
   process;
2. acquires the catalog write lock;
3. changes the in-memory metadata catalog;
4. commits the changed catalog objects and the change-log entry in one DuckDB
   transaction;
5. the catalog service publishes the committed change set to the metadata
   service, which applies it atomically and makes that catalog version visible
   to subsequent queries; the coordinator independently applies the same
   committed change-log tail to its read-only mirror.

The coordinator session manager owns the session registry, tokens, pending
result tickets and resource assignment; the Flight gateway is only a protocol
adapter above the Flight session RPC.

A session resolves metadata after it receives a command, so it observes the
latest published snapshot for each query. Catalog DDL is not sent to session
workers and is not exposed as Flight SQL.

If publication fails after the DuckDB commit, the mutating call returns an error
instead of a success response. The committed catalog version stays durable in
the catalog and change log; the next mutation retries publication from the last
published version. Visibility is therefore never silently advanced while the
read model is unavailable.

### 6.4 Replication, read-only replicas and manual failover

High availability is implemented as an asynchronous, logical catalog replication
topology with manual failover. A primary is the only writable node. One or more
read-only replicas pull committed catalog change sets from it, serve read
queries against the same logical data, and can be promoted explicitly.

The replication path is:

1. Catalog commits append a change set to `catalog_change_log` in the same
   transaction as the catalog mutation.
2. On a primary, the coordinator's replication service exposes
   `mdtpdb_replication` as an Arrow Flight action on the normal Flight port.
   The action requires `replication.token` and supports `identity` and `changes`
   requests; `changes` accepts `after`, `limit` and an optional long-poll
   `wait_ms`. The response includes the primary's cluster/node identity, epoch,
   current catalog version and ordered change sets. There is no separate HTTP
   replication listener.
3. A replica starts a `ReplicaWorker` when replication is enabled with
   `role: replica`. The worker validates `cluster_id`, epoch and catalog version
   against its local `replication.state.json`, checks that files referenced by
   the change set exist at the expected shared paths when `verify_files` is
   enabled, and applies only the next expected version through the replica
   catalog service. A gap, epoch mismatch or version regression stops replication
   in `resync_required`; re-seeding is manual.
4. The replica reports `applied_version`, `primary_version`, `lag_versions`,
   state and last error through `mdp.replication_status`,
   `mdp_replication_status()` and `mdp.server_info`.

Only catalog metadata is replicated. Parquet files are not streamed by MDTPDB;
they must be visible at the same paths on primary and replica through a shared
or replicated filesystem. `metadata_db`, `replication.state.json`, `dml.wal`,
the DML queue and node-local temporary state are not shared. The tested
deployment uses MooseFS with a primary master/chunkserver and a replica
chunkserver/metalogger, but MooseFS remains an external dependency and its
metadata master is a single point of failure; the metalogger is not an automatic
standby master.

`role: replica` forces server-wide read-only mode even when `read_only: false`.
SELECT, SHOW/metadata queries and temporary tables remain available, while
persistent DDL/DML, ingestion, compaction, backups and other mutating operations
are rejected with SQLSTATE `25006`. A standalone server may also run read-only
with replication disabled.

Promotion is manual:

1. Stop or fence the old primary; MDTPDB has no distributed lease or quorum and
   cannot prove that another primary is still accepting writes.
2. Call `mdp_promote_replica([force])` on the replica. It stops the replica
   worker, releases read-only mode, increments the local epoch, persists
   `role=primary` and starts writer services (DML scheduler and compaction).
3. Update clients and the data-layer fencing/failover procedure. Do not run two
   writable primaries for the same data roots.

Replication is asynchronous: the primary does not wait for a replica before
committing, so RPO is the replication lag. There is no automatic failover,
leader election, synchronous acknowledgement, automatic re-seed or protection
against deleting files still needed by a lagging replica unless the shared data
layer provides retention. The replica's local metadata database must be seeded
from a consistent primary metadata snapshot before replication starts.

## 7. Storage architecture

### 7.1 Managed tables and manifests

A managed table is a catalog object with a parquet location and a file
manifest. The logical table name is not a filesystem path visible to SQL
clients. Partitioned tables extend the manifest model with per-partition
manifests and policies.

Write visibility follows one rule: a file is atomically published before a
manifest references it. A new parquet file is written to a temporary sibling,
synced, renamed, and the parent directory is synced where the platform
supports it. The coordinator then commits the manifest change and publishes a new
catalog snapshot. Destructive catalog operations commit metadata before old
files are removed. Compaction uses the same manifest discipline; it is
described in section 5.6.

### 7.2 Why parquet folders instead of DuckDB tables

Storing managed tables inside a shared DuckDB database is incompatible with
this process model. A DuckDB database file is a single-writer resource: one
process owns writes, and file locking prevents independent processes from
sharing the same writable database. MDTPDB has many session processes, each
with its own DuckDB, while the catalog service is the only writer of shared
table state. If managed data lived in one shared DuckDB file, execution would have to
pass through a single writer process, or use a read-only database image that
cannot provide the same manifest, compaction and visibility semantics. For
this multi-process architecture, parquet folders are effectively the only
practical storage choice.

The folder layout also gives MDTPDB control over the storage lifecycle: file
naming, partition layout, compaction, retention, atomic manifest swaps, orphan
cleanup, backups and read-only external tables. A managed table is a set of
parquet files plus catalog metadata, so data can be moved, copied or recovered
without exporting it from another engine.

The cost is that MDTPDB owns the visibility and consistency machinery:
manifests, garbage collection, crash recovery and catalog publication have to
be implemented and maintained explicitly.

### 7.3 Partitioning and retention

RANGE and LIST partitioning is catalog-managed. A partitioned table stores a
partition policy and a manifest per partition. On ingest or DML, the coordinator can
create missing RANGE partitions automatically; retention can prune expired
partitions. Partition leases coordinate concurrent DML, compaction, retention
and partition DDL; query tickets also hold version-pinned reader leases for the
duration of their result stream.

Retention removes expired partitions only after the catalog change is committed.
With an active reader lease, retention is deferred. Old files are then cleaned
up by best-effort GC; a failure leaves data in place rather than creating a
catalog entry that references missing data.

### 7.4 Recovery and garbage collection

Schema moves and detach operations use a small durable move journal. An intent
is written before the rename and removed in the same catalog transaction as
the final metadata change. Startup recovery resolves a surviving intent by
rolling the filesystem back to the source path. Cross-filesystem moves are
rejected; a journaled copy path is future work.

Permanent DML uses a binary WAL: a job is recorded before it enters the
in-memory queue, and startup replays unfinished work. The DML queue is bounded
and serializes work per table while allowing different tables to proceed in
parallel.

Garbage collection is best-effort. Old compacted files are removed after the
configured grace period; with an active reader lease they are retained until
the lease is released. A startup sweep removes unreferenced managed files and
staging directories. The restore drill is
`test_backup_metadata_and_manifest_restore_drill`.

The DuckDB catalog runs `CHECKPOINT` after commit (on POSIX it also fsyncs the
catalog file and parent directory); a failed commit reloads in-memory metadata,
and a failed reload puts the service into degraded mode. Metadata service state
is a derived cache and must be rebuilt after restore. The storage contract and
`backup.md` document current guarantees, RPO/RTO and remaining boundaries:
external/S3 data, cross-filesystem moves, and the absence of PITR (PITR is not
planned because there is no table transaction log). The HA
topology adds asynchronous catalog replication, but parquet files still come
from the shared or replicated filesystem, and `dml.wal`/the DML queue remain
node-local.

### 7.5 Planned extension: richer table model

Today's table object in the catalog is essentially a schema plus a parquet
location and manifest (and, for partitioned tables, partition policies and
manifests). The architecture is intended to evolve this model further:

- **Column statistics** — min/max, null counts, cardinality and other
  planner/optimizer statistics stored as catalog-managed table metadata.
- **Separate field indexes** — independently managed index structures for
  selected fields, referenced by the table rather than treated as an
  unrelated external cache.
- **Planner and rewriter integration** — statistics and indexes should help
  pruning and access-path selection while preserving the same snapshot and
  visibility rules as table manifests.
- **Lifecycle coupling** — DML, compaction, retention, moves and backup must
  update or invalidate statistics and indexes together with the data they
  describe. A stale index must never expose rows that are not visible through
  the current table snapshot.

This is a planned direction, not current functionality. The important
architectural point is that the catalog already owns the table definition and
its data manifest, so statistics and per-field indexes can be added as
catalog-managed artifacts instead of being bolted onto session processes.

## 8. Resource management and observability

### 8.1 Resource model

The coordinator's resource manager computes one automatic limit per session at
startup: threads come from the usable physical-core table, and memory is
`worker_budget * threads / physical_cores`. The worker budget is
`workers.process_memory_mb` when set, otherwise `workers.cgroup_memory_mb`,
otherwise 80% of physical RAM (20% for the control plane). Limits are not
reservations, so concurrent sessions compete first-come-first-served and may
overcommit. A user with the `CONNECT` privilege on the database (or a
superuser) can request larger limits for a session. Without cgroup/Job Object
memory limits the server runs in an unsafe mode; DuckDB `memory_limit` is not an
OS hard cap.

Limits are applied to DuckDB before query execution. In addition,
`sessions.max_active_operations` (default 0, disabled) provides a FIFO admission
limit shared by interactive queries, DML execution, ingestion streams and
compaction merge batches. A slot is acquired before heavy work and released on
completion, error, cancellation or session close; queued operations wait rather
than starting another heavy job.

Background data workers have their own DuckDB limits: `dml.worker_memory_mb` /
`dml.worker_threads` for each DML worker and `compaction.merge_memory_mb` /
`compaction.merge_threads` for the merge worker. `workers.process_memory_mb`
optionally adds a per-process OS memory cap for execution workers via Windows
Job Objects or, on Linux, cgroup v2 leaves under `workers.cgroup_root`; on
Linux, `workers.cgroup_memory_mb` caps the shared parent cgroup over all child
leaves. `sessions.max_active_operations` adds a count-based admission queue
shared by sessions and workers; a memory-weighted reservation budget remains
future work. Windows Job Objects and Linux cgroup leaves with `cgroup.kill`
provide lifecycle containment where configured.

### 8.2 Query progress

DuckDB reports progress inside the session process. A session worker runs a
watcher thread that polls `query_progress()` while a query is active and writes
the value into shared memory. The coordinator's session registry reads that shared
value without blocking the worker. `mdp.sessions` and
`mdp.active_queries` expose the resulting percentage alongside query start
time, state, CPU/I/O and memory data. If DuckDB has no progress estimate, the
value is exposed as `NULL`.

### 8.3 Cancellation

Cancellation crosses the process boundary through shared state. The coordinator
sets a cancellation event for the target session; a watcher thread in the
worker calls DuckDB's interrupt mechanism while a query is running. DuckDB
returns an interrupted-query error, the client receives SQLSTATE `57014`, and
the session remains usable for the next query. The coordinator checks that the
caller owns the session or is a superuser.

Permanent DML has a separate queue-level cancellation path. A superuser or the
job owner calls `mdp_cancel_dml('<operation_id>')`. A queued job is removed from
the queue and marked `cancelled` immediately; a running job is signalled through
the catalog write scheduler to the coordinator's DML worker, where a shared
cancel event makes a watcher call DuckDB `interrupt()`. The job remains
`running` until the worker stops, then the scheduler records `cancelled` with
SQLSTATE `57014`, writes a `done` record to the DML WAL so a restart does not
replay it, and discards uncommitted staging files. Session cancellation
(`mdp_cancel`/`mdp_kill`) and permanent DML cancellation remain distinct.

### 8.4 Observability

System views such as `mdp.sessions`, `mdp.active_queries`, `mdp.dml_queue`,
`mdp.compaction_tables`, and storage/privilege views are assembled by the
coordinator from its live runtime state. The PostgreSQL gateway forwards
`mdp.*` system queries over the gateway RPC; the coordinator evaluates them
against Arrow tables built from the current snapshot, which is why progress and
session monitoring remain available while a session is busy executing a query.

Administrators also inspect `mdp.replication_status` (role, read-only policy,
cluster/node, epoch, applied/primary versions, lag, state and last error),
`mdp.server_info` (`mode`, `read_only` and the `catalog_replication`
capability) and the DML queue/WAL views.

The server also exposes health and Prometheus metrics (including host,
session, query, DML and compaction information). PostgreSQL catalog emulation
(`pg_catalog`, `information_schema`) is served from the coordinator snapshot, not
from a session-local DuckDB catalog.

## 9. Security model

<a id="security-boundaries"></a>

### 9.1 Authentication

PostgreSQL and Flight authenticate against catalog users. When users exist,
Flight requires a user/password login and subsequent calls use a session
token. The PostgreSQL gateway verifies the password during connection
authentication through the coordinator; bootstrap users are created only when
the catalog is empty.

PostgreSQL and Flight listeners can use TLS; metrics can also be protected by
TLS and an optional bearer token.

### 9.2 Authorization

Catalog privileges are checked in the coordinator for catalog operations and in the
session rewrite for query reads. Direct file-reading functions are rejected in
session SQL. `mdp.*` system views are filtered by user identity; storage and
privilege views require superuser access.

### 9.3 Process and filesystem boundaries

Session and data workers are execution-isolated processes, not a hard OS
security boundary: they run under the server account. Data workers receive
only work-specific payloads and paths and never open the catalog; manifest state
is changed by the coordinator through the catalog service. Deployment filesystem
permissions therefore remain part of the security boundary.

Sessions cannot call arbitrary file readers; data access goes through the
catalog rewriter and the published metadata subset. This is an application-level
boundary, not a substitute for OS-level isolation of untrusted users.

## 10. Invariants and limitations

### 10.1 Guarantees

- The catalog service is the single writer of catalog state; catalog mutations
  are serialized in that process and committed transactionally before
  publication. The coordinator keeps only a read-only mirror.
- A query resolves a consistent metadata snapshot for its statement; workers
  do not use the coordinator's mutable metadata catalog.
- Managed parquet visibility is defined by manifests: new files are published
  before a manifest references them, and destructive operations commit the
  catalog before deleting old files.
- Permanent DML is recorded in the WAL before the client receives a successful
  enqueue response; per-table ordering is preserved by the DML queue.
- Move operations use a durable journal and startup recovery; same-filesystem
  rename is required.
- Session workers are isolated processes; an individual session can be
  cancelled or terminated without stopping other sessions or the coordinator.
- DML, ingestion, compaction planning/GC and compaction merge work runs in
  separate processes; a worker failure does not make the coordinator perform
  heavy work.
- Restart supervision is implemented for the catalog and metadata services,
  compaction merge, DML, ingestion, compaction-maintenance and PostgreSQL/Flight
  gateway processes. Catalog restart reconnects RPC clients, refreshes the
  coordinator mirror and reattaches the DML scheduler; metadata restart reloads
  its persisted snapshot/version. A replica applies only the next exact catalog
  version after validating cluster, epoch and referenced files, and records
  local role/epoch state; promotion is explicit and manual.

### 10.2 Non-guarantees

- No multi-master, quorum, synchronous replication, distributed transactions or
  automatic failover. The supported HA topology is asynchronous catalog
  replication with read-only replicas and manual promotion; the operator must
  fence the old primary before promotion.
- No global multi-statement transactions across parquet tables; PostgreSQL
  transaction commands are compatibility behavior only.
- Reader leases protect managed files, but not external/S3 objects or deletions
  performed outside MDTPDB. Destructive DDL with active readers is rejected or
  deferred; callers retry.
- Exactly-once Flight ingestion/CTAS applies only when a `request_id` or SQL hint
  is supplied; without one, append remains at-least-once. A `request_id` must be
  stable across retries and must not be reused for a different operation.
- RPO/RTO are defined for a single node and backups; there is no PITR (not planned) or
  automatic failover. In an HA topology, replica RPO equals the catalog
  replication lag and data-file availability depends on the shared/replicated
  filesystem. Backups remain manual and RPO equals the interval between
  successful copies. A lagging replica can reference files deleted by the
  primary unless the data layer retains them; there is no automatic re-seed.
- If metadata reload fails after a commit error, the catalog service enters
  degraded mode and requires a restart; this is fail-closed. External file side
  effects already completed are not rolled back.
- `workers.process_memory_mb` provides an optional per-process cap through
  Windows Job Objects or Linux cgroup v2 leaves under `workers.cgroup_root`; on
  Linux, `workers.cgroup_memory_mb` adds an aggregate cap on the shared parent
  cgroup for all child leaves. `sessions.max_active_operations` adds a
  count-based FIFO admission queue shared by interactive queries, DML,
  ingestion and compaction merges; a memory-weighted reservation budget remains
  future work. Data-worker DuckDB limits remain engine-level limits. Linux
  cgroup usage requires a delegated cgroup v2 directory with the memory
  controller available; the supervisor falls back to the watchdog otherwise.
- Both public frontends run in supervised gateway processes; gateway restarts
  drop existing client streams while coordinator-owned session workers remain
  governed by the session manager and reaper.
- Query result and ingestion bulk paths bypass coordinator payload relay:
  query batches are read by the Flight gateway directly from session-worker
  shared memory, and ingestion batches are streamed by the gateway directly to
  a leased ingestion worker.
- DML and Flight partitioned data paths run through workers with atomic
  partition commits. Empty-stream Flight uploads and no-data-worker bootstrap
  callers still use the direct catalog ingest fallback; permanent DML has no
  coordinator DuckDB/parquet fallback.
- A session process is not a hard OS security boundary; all workers run under
  the server account.

### 10.3 Rejected or forbidden operations

- Direct file readers/writers and dynamic SQL helpers in session SQL are
  rejected; file access must go through catalog objects.
- Cross-filesystem moves are rejected.
- External/S3 tables are read-only; managed parquet tables participate in the
  compaction and retention lifecycle.
- Flight SQL transactions/savepoints and Substrait plans are not supported.
- Updating a partition key (row movement between partitions) is not supported.

## 11. Architecture decisions

Formal ADR files are maintained in [doc/adr](adr/README.md). This table is the
compact decision log for the current architecture; proposed changes are recorded
as ADRs. The target process architecture is described in
[ADR-0001](adr/0001-target-process-architecture.md), the catalog/transaction
service contract in [ADR-0002](adr/0002-catalog-transaction-service.md), and the
data-write transaction protocol in
[ADR-0003](adr/0003-data-write-transaction-protocol.md). The proposal is
partially implemented on `feature/process-isolation`: DML, ingestion,
compaction planning/GC and compaction merge work runs in separate processes,
and the authoritative catalog service runs in its own process, hosts the DML
WAL/queue scheduler, publishes to the metadata service directly and the
coordinator keeps only a read-only mirror. The PostgreSQL and Flight frontends
run in separate supervised gateway processes. Catalog and metadata services are
also supervised locally. High availability is a manual-failover topology with
asynchronous catalog replication to read-only replicas; there is no automatic
failover or quorum. Related design records and contracts are linked below.

| Decision | Rationale | Reference |
|---|---|---|
| PostgreSQL frontend over Arrow Flight | One execution path for SQL clients and Flight clients; Flight remains the internal and future node-to-node protocol. | This document, section 4; SQL reference. |
| Protocol-neutral SQL command dispatcher | PostgreSQL and Flight SQL share catalog DDL, CTAS and DML semantics; adapters keep wire format, error mapping and protocol compatibility. | This document, sections 4.2 and 10.3; [Flight SQL](flight-sql.md). |
| Session per process with its own DuckDB | Isolate engine memory, threads, crashes and temporary state from the coordinator; contain pathological queries; allow cancellation/termination. | Sections 1, 3 and 8. |
| Catalog service owns the catalog; coordinator keeps a read-only mirror | Catalog has a single writer in a containment process; sessions receive immutable, query-sized snapshots from a separate metadata service. | Section 6; [storage contract](ru/storage-compatibility-contract.md). |
| Parquet folders instead of internal DuckDB tables | DuckDB's single-writer/file-locking model is incompatible with many independent session engines; parquet folders give control over compaction, retention, manifests and recovery. | Section 7; [partitioning](partitioning.md). |
| Coordinator-side permanent writes and async DML | One writer for shared data and catalog; WAL durability, per-table ordering, backpressure and a responsive client connection. | Section 5; [storage contract](ru/storage-compatibility-contract.md). |
| Rewrite-based access control | SQL can reference logical tables while direct file access stays behind catalog rules. | Sections 4 and 9; SQL reference. |
| Shared-memory Arrow streaming | Avoid copying large results through Python objects and provide backpressure. | Section 4.4. |
| Single-writer primary with asynchronous read-only replicas | Catalog state has one writer per epoch; replicas apply committed change sets in order and serve reads, while manual promotion increments the epoch. | Section 6.4; [replication](replication.md); [HA runbook](ha.md); [Roadmap](../ROADMAP.md). |

### Related documents

- [SQL reference](sql-reference.md)
- [User guide](user-guide.md)
- [Administrator guide](admin-guide.md)
- [Deployment](deployment.md)
- [High availability runbook](ha.md)
- [Catalog replication and read-only replicas](replication.md)
- [Backup and restore](backup.md)
- [Partitioning](partitioning.md)
- [Storage Compatibility Contract](ru/storage-compatibility-contract.md)
- [Reader pinning vision](ru/reader-pinning-vision.md)
- [Metadata rollback vision](ru/metadata-rollback-vision.md)
