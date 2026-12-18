# MDTPDB — Architecture

MDTPDB is a single-node analytical database. It exposes a PostgreSQL wire
endpoint for SQL clients and an Arrow Flight endpoint for data loading,
queries and administration. Table data is stored as parquet, query execution is
delegated to DuckDB, and a catalog defines tables, file manifests, partitions,
users and privileges.

This document describes the high-level architecture and the reasons behind its
main design choices. Detailed SQL behavior is in the SQL reference; durability
guarantees and known gaps are in the storage compatibility contract.

## Query execution architecture

Each client connection gets its own analytical session, and each session is
served by a **separate worker process with its own DuckDB instance**. The
parent process remains the control plane and owns the catalog, sessions, DML
and compaction. This separation is deliberate:

- SQL is supplied by users, and statement cost is not inherently bounded: a
  single query can produce a pathological plan, for example a cross join over
  billion-row tables. The worker process is the containment boundary: the
  parent can cancel that query or terminate the worker without affecting other
  sessions or the control plane. Cancellation cooperatively interrupts DuckDB;
  killing the worker is the fallback for a stuck process.
- Idle sessions can be stopped after a timeout, releasing their process memory
  even if DuckDB's internal memory accounting is not sufficient on its own.
- The session reaper bounds the cost of leaked session state by reclaiming
  idle workers; a stuck session can be terminated administratively without
  affecting other sessions.
- The operating system exposes per-process I/O, CPU and memory counters, which
  are used for session and query monitoring.
- The process boundary is the basis for a future global memory limit for child
  processes — for example via cgroups on Linux or Job Objects on Windows.

The global per-child-process memory cap is not implemented yet and is planned
for an upcoming version. Currently the parent limits the number of sessions
and assigns per-query DuckDB memory/thread limits.

## 1. Component model

```text
                         ┌──────────────────────── parent process ─────────────────────────┐
PostgreSQL clients ─────►│ PostgreSQL frontend ──► internal Flight client                  │
                         │        │                                                        │
                         │        └── catalog / system queries ──► catalog service         │
                         │                                                               │
Arrow Flight clients ───►│ Flight server ──► session manager ──► session worker process   │
                         │        │                                      │                │
                         │        ├──► DML queue / WAL                   ├──► DuckDB      │
                         │        ├──► compaction worker                 ├──► parquet     │
                         │        └──► admin actions                     └──► metadata    │
                         │                                                      ▲         │
                         │ catalog service ──► metadata DB                      │         │
                         │        │                                             │         │
                         │        └──────────────► metadata service ◄───────────┘         │
                         └───────────────────────────────────────────────────────────────┘
                                           ▲
                                           │ published snapshot / per-query subset
                                     metadata service process
```

| Component | Process | Responsibility |
|---|---|---|
| PostgreSQL frontend | parent | PostgreSQL wire protocol, authentication, catalog and system-query dispatch, transaction/DML compatibility, and streaming results. |
| Flight server | parent | Arrow Flight API: sessions, queries, ingestion, health, compaction, backup and administrative actions. |
| Session manager | parent | Creates and tracks session workers, enforces the session limit and assigns per-query resources. |
| Session reaper | parent thread | Suspends idle session workers after the configured timeout and removes stale session directories. |
| Session worker | child process | Owns a session-local DuckDB engine, resolves catalog metadata, rewrites SQL, executes queries and streams Arrow batches. |
| Catalog service | parent | Owns the authoritative metadata graph and catalog database; performs DDL, manifest changes, partitions and move recovery. |
| Metadata service | separate process | Holds the latest published catalog snapshot and answers per-query metadata subset requests. |
| DML pipeline | parent | Validates permanent DML, writes it to the WAL, queues it per table and applies parquet/manifest changes. |
| Compaction worker | parent thread | Merges small parquet files and removes unreferenced files after the configured grace period. |
| Observability | parent | Session state, progress, counters, system views and metrics. |
| Storage | filesystem | Catalog database, parquet data, table manifests, DML WAL, session DuckDB files and recovery state. |

The parent process is the control plane. Session workers never write catalog
metadata or talk to each other directly; all shared coordination goes through
the parent, the catalog snapshot and the metadata service.

## 2. Processes and communication

MDTPDB runs one parent process, one metadata-service process and one session
worker process per logical session. The parent owns the catalog and starts or
stops workers; the metadata service serves catalog snapshots; workers execute
SQL.

| Link | Transport | Purpose |
|---|---|---|
| PostgreSQL client → PostgreSQL frontend | PostgreSQL wire | Authentication, SQL, transaction and DML commands, result streaming. |
| PostgreSQL frontend → Flight server | Internal Arrow Flight client over loopback | Sends ordinary queries to the session layer and receives Arrow streams. |
| Flight client → Flight server | Arrow Flight | Session login, queries, ingestion, health, compaction, backup and cancellation. |
| Parent → metadata service | ZeroMQ request/reply | Publish a complete catalog snapshot; resolve a query-specific subset. |
| Parent ↔ session worker | ZeroMQ command/reply channels, shared-memory Arrow slots and shared status values | Send SQL, receive Arrow batches, propagate cancellation, limits and progress. |
| Catalog service ↔ metadata DB | DuckDB connection | Transactional reads and writes of catalog tables. |
| Parent ↔ storage | Filesystem | Parquet files, manifests, WAL, catalog database and session databases. |

A session worker is created on Flight `login` or lazily on the first
non-catalog query of a PostgreSQL connection. The parent keeps the session
record and worker handle. An idle worker can be suspended; its DuckDB file
remains on disk and a later query starts a new child process for the same
session. A worker has no direct channel to another worker.

The metadata service is a separate process so that a session never needs a
mutable reference to the parent's catalog graph or a second writer connection
to the catalog database. It receives complete published snapshots and returns
only the part needed by one query.

## 3. Query path

### 3.1 PostgreSQL frontend

The PostgreSQL frontend is intentionally not a query engine. It handles the
PostgreSQL protocol and decides which side owns each statement:

- authentication and connection/session metadata;
- catalog DDL and catalog administration in the parent;
- `mdp.*` system views and PostgreSQL catalog emulation (`pg_catalog`,
  `information_schema`) from the current parent snapshot;
- transaction commands accepted for client compatibility;
- permanent `INSERT`/`UPDATE`/`DELETE` through the parent-side DML pipeline;
- ordinary analytical queries, which are sent to the local Flight server.

Catalog commands do not go through Flight and do not start a DuckDB session
query. When a PostgreSQL connection needs data execution, it opens a Flight
session lazily. The connection then uses that session for its queries. One
logical session is one worker process.

A regular query is executed along this path:

```text
PostgreSQL client
  -> PostgreSQL frontend
  -> local Flight server
  -> session worker
       -> resolve metadata snapshot for this SQL
       -> rewrite catalog tables/views into parquet reads
       -> execute in DuckDB
       -> Arrow batches through shared-memory slots
  -> Flight stream
  -> PostgreSQL frontend
  -> PostgreSQL client
```

The PostgreSQL frontend forwards the Arrow stream rather than materializing
the whole result. This keeps large result sets streaming and lets the same
session execution path serve both PostgreSQL and Arrow Flight clients.

### 3.2 Arrow Flight

A Flight client creates a session with `login`, then sends SQL through the
Flight query API. The server returns the schema and a ticket; result batches
are consumed from the ticket. Queries use the same session metadata resolution,
SQL rewrite and DuckDB execution as PostgreSQL queries. Session tokens are
attached to subsequent Flight calls.

Flight also carries operations that are not SQL: data ingestion, health,
manual compaction, metadata backup, cancellation, session termination and
administrative actions. Catalog DDL is intentionally not a Flight SQL feature
in this architecture; it belongs to the PostgreSQL frontend.

### 3.3 Catalog changes and system queries

The catalog service runs in the parent process. A DDL operation:

1. validates names, privileges, ownership and object state;
2. acquires the catalog write lock;
3. changes the in-memory metadata graph;
4. commits the changed catalog objects in one DuckDB transaction;
5. publishes a new immutable snapshot to the metadata service.

Normal catalog writes do not reload the whole catalog. They update the
authoritative in-memory graph, save only dirty/deleted objects, then publish.
A session resolves metadata after it receives a command, so it observes the
latest published snapshot for each query.

System views such as `mdp.sessions`, `mdp.active_queries`, `mdp.dml_queue`,
`mdp.compaction_tables` and storage/privilege views are assembled by the
parent from its live runtime state. The PostgreSQL frontend executes the
query against that synthesized data locally, without sending it to a session
worker.

### 3.4 Writing data

There are three write paths:

| Path | Owner | Behavior |
|---|---|---|
| Arrow Flight ingestion (`do_put`) | Parent | Receives an Arrow stream, writes parquet and commits the table manifest/registration in the catalog. |
| Permanent DML | Parent | Parses and validates `INSERT`/`UPDATE`/`DELETE`, records the job in the WAL, queues it per table and applies parquet/manifest changes through the DML pipeline. |
| `CREATE TABLE ... AS SELECT` / `CREATE OR REPLACE TABLE ... AS SELECT` | Parent plus session | The session writes the query result to a staging parquet file; the parent promotes the file and updates the table manifest. |

Permanent DML is covered separately in section 4. DML on session-local
temporary tables is native DuckDB work inside the session and does not use
the durable DML queue.

### 3.5 Partitioning and maintenance

Partitioning is catalog-managed. A partitioned table stores a partition policy
and a manifest per partition. On ingest or DML, the parent can create missing
RANGE partitions automatically; retention can prune expired partitions.
Compaction operates per table or per active partition and swaps manifests
atomically. Partition leases coordinate concurrent DML, compaction, retention
and partition DDL; they are not reader leases.

The background compaction worker and manual compaction action merge small
parquet files, commit the new manifest, and remove old files only after the
configured grace period. The parent remains the owner of all manifest and
catalog changes.

## 4. DML

MDTPDB has two DML paths with different ownership and guarantees.

| Target | Execution | Visibility |
|---|---|---|
| Session temporary table | Synchronously in the session worker's DuckDB. | Only in that session. It is not in the catalog, WAL or shared queue. |
| Permanent managed table | Parent-side DML pipeline, asynchronously through a durable queue. | Shared. Visible after the manifest commit and the resulting catalog snapshot. |

Temporary-table DML is ordinary DuckDB work inside the session. The parent is
not involved, and the operation may use DuckDB's native `RETURNING` and other
session-local behavior. These tables live in the per-session DuckDB file and
are removed with the session.

Permanent DML is handled by the parent because shared parquet files and their
manifests have a single writer. A session worker is deliberately read-only
with respect to shared table data: if sessions rewrote shared files directly,
manifest updates, partition leases, retention and catalog publication could
race without a common owner.

The permanent path is:

1. The PostgreSQL frontend validates the statement, its target, privileges and
   statement shape, and builds a typed DML job.
2. The job is appended to the binary DML WAL before the client receives a
   successful enqueue response.
3. The job enters a bounded in-memory queue. One ordered worker processes jobs
   for a given table; different tables may proceed in parallel. Consecutive
   INSERT jobs may be coalesced to avoid producing many tiny parquet files.
4. A worker rewrites the affected files or writes a new file, then commits the
   manifest change and publishes the new catalog snapshot.
5. The operation status is visible in `mdp.dml_queue`. The client receives an
   operation id when the job is queued; an optional `WAIT` waits for that job
   to finish.

### Single-row INSERT and bulk loading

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

### UPDATE and DELETE cost

Permanent `UPDATE` and `DELETE` are not in-place row operations. They must read
the affected parquet files, rewrite them and publish a new manifest. The cost
therefore scales with the amount of affected data and can be very long for a
large table or many partitions. Such a job can also hold up later jobs for the
same table. Plan large UPDATE/DELETE operations as explicit maintenance work
and track their progress and queue position through `mdp.dml_queue`.

### Why permanent DML is asynchronous

The asynchronous contract follows from how the data is stored and owned:

- **Parquet files are immutable.** `UPDATE` and `DELETE` rewrite affected
  files; `INSERT` creates files and may later be compacted. The amount of work
  depends on the data volume and can be much longer than a row lookup.
- **Shared data has one writer.** The parent must serialize manifest changes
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
  snapshots while the parent prepares and commits a new manifest. Data becomes
  visible at the manifest commit, not at enqueue time.

Permanent DML has per-table ordering, not a global multi-statement transaction:
each job is an independent unit. Temporary DML remains synchronous because it
is private to one session and does not need catalog, manifest or cross-session
coordination.

## 5. Catalog and metadata design

The catalog is the source of truth for the logical database: databases,
schemas, tables, views, columns, partitions, owners, roles and grants. It is
stored in a DuckDB catalog database owned by the parent process. The in-memory
catalog graph is the working state; the DuckDB transaction makes changes
durable.

The metadata service holds a published, session-facing snapshot of that graph.
For each query, the service builds a small subset:

- tables and views referenced by the SQL, including view dependencies;
- the user, roles and relevant grants;
- default privileges needed for authorization;
- partition policy and column/type information used by the rewriter.

The service does not try to keep a copy of the full catalog in every session
process. This keeps worker startup and per-query metadata small and gives the
SQL rewriter a consistent snapshot for one statement. A snapshot version
identifies the published state; catalog changes do not mutate a snapshot that
a query has already resolved.

The catalog write lock serializes DDL, manifest updates, partition changes and
other catalog mutations. Session workers read published snapshots, while the
parent remains the only process that writes catalog state.

## 6. Query rewriting and privileges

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
the parent does not need to inspect or rewrite every query at execution time,
while the worker still cannot read arbitrary files. Catalog DDL is handled
earlier by the parent and is not part of the session rewrite surface.

## 7. Sessions, execution and resources

### 7.1 Lifecycle

The parent keeps a session registry and a worker handle. A new session
allocates its own DuckDB file. When an idle session reaches its timeout, the
parent can stop the child process while preserving the file; the next query
reopens it. On disconnect or server shutdown, the session is closed and its
temporary database is removed.

### 7.2 Session reaper

The session reaper is a background thread in the parent. It does not execute
queries and does not hold a catalog write lock. Its job is to keep session
resources bounded:

- it periodically scans registered workers and stops a child process whose
  session is idle longer than `sessions.idle_timeout_seconds`; the session
  record and its DuckDB file remain, so the next query starts a new process;
- it removes session directories that are no longer referenced by a live
  session after a grace period;
- on server startup, stale session storage is removed before workers are
  created.

Stopping an idle worker releases its process memory and shared-memory
segment. It is not a query cancellation mechanism: an active query is not
stopped by the reaper. A stuck or excessively long active session must be
cancelled or terminated through the administrative cancel/kill path.

### 7.3 Query progress

DuckDB reports progress inside the session process. A session worker runs a
watcher thread that polls `query_progress()` while a query is active and writes
the value into shared memory. The parent's session registry reads that shared
value without blocking the worker. `mdp.sessions` and `mdp.active_queries`
expose the resulting percentage alongside query start time, state, CPU/I/O and
memory data. If DuckDB has no progress estimate, the value is exposed as
`NULL`.

The PostgreSQL frontend intercepts `mdp.*` system queries and evaluates them
in the parent against Arrow tables built from the current session snapshot.
This is why progress and session monitoring remain available while a session
is busy executing a query.

### 7.4 Cancellation

Cancellation crosses the process boundary through shared state. The parent
sets a cancellation event for the target session; a watcher thread in the
worker calls DuckDB's interrupt mechanism while a query is running. DuckDB
returns an interrupted-query error, the client receives SQLSTATE `57014`, and
the session remains usable for the next query. The parent checks that the
caller owns the session or is a superuser.

### 7.5 Result transport and backpressure

Large results are never copied through Python objects one row at a time. The
worker writes Arrow IPC batches into fixed slots of a shared-memory segment.
The parent consumes a batch, returns the slot to a free-slot queue, and passes
the stream onward to Flight or PostgreSQL. The free-slot queue applies
backpressure, so a slow client does not force unlimited buffering inside the
parent.

The parent passes the stream through the protocol layer as Arrow batches. The
PostgreSQL path normalizes types and aligns buffers for the PostgreSQL/Arrow
transport; the Flight path keeps the Arrow representation.

### 7.6 Resource model

The parent's resource manager assigns per-query memory and thread limits based
on the configured session shares and the number of running queries. When the
number of concurrent queries exceeds the configured share count, limits fall
back to a more permissive OS-scheduled mode while thread counts are divided
between active queries. A user with the `CONNECT` privilege on the database
(or a superuser) can request larger limits for a session.

Limits are applied to DuckDB before query execution. The control plane itself
does not use a separate admission queue: a query starts when the protocol
layer accepts it, and the configured limits constrain its DuckDB execution.

## 8. Storage and data lifecycle

A managed table is a catalog object with a parquet location and a file
manifest. The logical table name is not a filesystem path visible to SQL
clients. Partitioned tables extend the manifest model with per-partition
manifests and policies.

### Why parquet folders instead of DuckDB tables

Storing managed tables inside a shared DuckDB database is incompatible with
this process model. A DuckDB database file is a single-writer resource: one
process owns writes, and file locking prevents independent processes from
sharing the same writable database. MDTPDB
has many session processes, each with its own DuckDB, while the parent is the
only writer of shared table state. If managed data lived in one shared DuckDB
file, execution would have to pass through a single writer process, or use a
read-only database image that cannot provide the same manifest, compaction and
visibility semantics. For this multi-process architecture, parquet folders are
effectively the only practical storage choice.

The folder layout also gives MDTPDB control over the storage lifecycle: file
naming, partition layout, compaction, retention, atomic manifest swaps, orphan
cleanup, backups and read-only external tables. A managed table is a set of
parquet files plus catalog metadata, so data can be moved, copied or recovered
without exporting it from another engine.

The cost is that MDTPDB owns the visibility and consistency machinery:
manifests, garbage collection, crash recovery and catalog publication have to
be implemented and maintained explicitly.

### Planned extension: richer table model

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

Write visibility follows one rule: a file is atomically published before a
manifest references it. A new parquet file is written to a temporary sibling,
synced, renamed, and the parent directory is synced where the platform
supports it. The parent then commits the manifest change and publishes a new
catalog snapshot. Destructive catalog operations commit metadata before old
files are removed. Compaction follows the same order: write merged files, swap
the manifest, then perform best-effort garbage collection after the grace
period.

Schema moves and detach operations use a small durable move journal. An intent
is written before the rename and removed in the same catalog transaction as
the final metadata change. Startup recovery resolves a surviving intent by
rolling the filesystem back to the source path.

Permanent DML uses a binary WAL: a job is recorded before it enters the
in-memory queue, and startup replays unfinished work. The DML queue is bounded
and serializes work per table while allowing different tables to proceed in
parallel.

The catalog database is the catalog's durable state, but it is not a
replacement for an operational backup. The storage contract documents the
current guarantees and the remaining gaps, including reader leases, rollback
of in-memory metadata after a failed persist (still a proposed design, not
implemented), and catalog checkpoint/backup drills.

## 9. Key design decisions

| Decision | Why | Consequence |
|---|---|---|
| PostgreSQL frontend over Arrow Flight | One execution path for SQL clients and Flight clients; Flight remains the internal and future node-to-node protocol. | A PostgreSQL query crosses an internal Flight hop; PostgreSQL-specific behavior lives in the frontend. |
| Session per process with its own DuckDB | Isolate engine memory, threads, crashes and temporary state from the parent control plane. | Process/shared-memory overhead; explicit lifecycle and IPC management. |
| Parent-owned catalog with a separate metadata service | Catalog has a single writer; sessions receive immutable, query-sized snapshots instead of sharing a mutable graph or catalog connection. | Catalog mutations are serialized; snapshot publication is part of the catalog path. |
| Parquet plus catalog manifests | Data remains directly readable parquet; visibility and cleanup are controlled by catalog metadata. | Every shared write must update a manifest; compaction and garbage collection are explicit. |
| Parent-side permanent writes | One writer for shared data and catalog; sessions remain read-only against managed tables. | Permanent DML is asynchronous and inventory-visible in the DML queue; temporary DML stays native. |
| Rewrite-based access control | SQL can reference logical tables while direct file access stays behind catalog rules. | The accepted SQL surface is deliberately limited; unsupported DuckDB features are rejected. |
| Shared-memory Arrow streaming | Avoid copying large results through Python objects and provide backpressure to slow clients. | Parent and workers need compatible IPC, shared-memory sizing and lifecycle handling. |
| No distributed coordinator | The current architecture targets one node and one catalog writer. | No HA, replication, cross-node transactions or multi-node snapshot isolation. |

## 10. Scope and current limits

- One server process owns one catalog; there is no multi-node coordination,
  replication or automatic failover.
- PostgreSQL transaction commands are accepted for client compatibility, but
  there is no global multi-statement transaction that spans parquet tables.
- Sessions are execution-isolated processes, not a hard OS security boundary;
  they run under the server account.
- Catalog DDL is a parent-side surface. Flight does not expose arbitrary
  catalog DDL as SQL.
- Permanent DML is queued and asynchronous. Temporary-table DML remains
  native DuckDB and is session-local.
- External/S3 tables are registered, read-only table references; managed
  parquet tables are the tables that participate in the compaction and
  retention lifecycle.
- Cross-filesystem moves are rejected. A journaled copy path is future work.
- Explicit reader leases/snapshot pinning are not implemented yet. Compaction
  and deletion use manifest ordering, a grace period and partition leases for
  concurrent writes; the storage contract records the remaining gaps.
- MDTPDB is an OLAP derived store. Keep source data or backups for recovery;
  see the storage compatibility contract for the detailed durability model.

## 11. Security boundaries

- PostgreSQL and Flight authenticate against catalog users. Once users exist,
  Flight requires a user/password login and subsequent calls use a session
  token.
- The PostgreSQL and Flight listeners can use TLS; metrics can also be
  protected by TLS and an optional bearer token.
- Catalog privileges are checked in the parent for catalog operations and in
  the session rewrite for query reads. Direct file-reading functions are
  rejected in session SQL.
- Catalog and manifest state is readable by the server account, not by SQL
  clients through the session process. The deployment's filesystem permissions
  remain part of the security boundary.
- `mdp.*` system views are filtered by user identity; storage and privilege
  views require superuser access.

See the administrator guide for deployment, TLS and operational hardening.

## 12. Related documents

- [SQL reference](sql-reference.md)
- [User guide](user-guide.md)
- [Administrator guide](admin-guide.md)
- [Deployment](deployment.md)
- [Backup and restore](backup.md)
- [Partitioning](partitioning.md)
- [Storage Compatibility Contract](ru/storage-compatibility-contract.md)
- [Reader pinning vision](ru/reader-pinning-vision.md)
- [Metadata rollback vision](ru/metadata-rollback-vision.md)
