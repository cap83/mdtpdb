# FAQ — ModiTopDB

## Table of Contents

- [What does the name stand for?](#what-does-the-name-stand-for)
- [Why is it written in Python?](#why-is-it-written-in-python)
- [Where can ModiTopDB be useful to me?](#where-can-moditopdb-be-useful-to-me)
  - [Example: heavy Power BI reports](#example-heavy-power-bi-reports)
- [When is it not a good fit?](#when-is-it-not-a-good-fit)
- [Why not ClickHouse?](#why-not-clickhouse)
- [Why Flight SQL?](#why-flight-sql)
- [How does ModiTopDB scale?](#how-does-moditopdb-scale)
- [What about fault tolerance?](#what-about-fault-tolerance)
- [How easy is it to customize ModiTopDB for my needs?](#how-easy-is-it-to-customize-moditopdb-for-my-needs)
- [Is it free? Can I review the code and build my own version?](#is-it-free-can-i-review-the-code-and-build-my-own-version)

## What does the name stand for?

**ModiTopDB** stands for **Modifiable Tabular Platform**:

- **Modi** — from *modifiable*;
- **T** — *tabular*;
- **P** — *platform*.

In simple terms, it is a tabular platform that can be adapted to your tasks. Technical names of the repository, packages, Docker image and environment variables remain `mdtpdb`, `MDTPDB_*`, and so on.

## Why is it written in Python?

Python was chosen for development speed, readability and its rich ecosystem: DuckDB, Arrow, pandas, SQLAlchemy, Airflow and other tools already work well with it. This makes it possible to develop the product quickly and integrate it easily into Python pipelines. The price of this choice is a small overhead at the API and control layer; data execution remains in native components.

At the same time, Python (the main code is Python 3.12) in ModiTopDB is the control and integration layer, not the layer that itself counts billions of rows.

Python is responsible for the catalog, permissions, sessions, SQL handling, protocols and component coordination. Heavy lifting is done by other parts:

- analytical queries are executed by **DuckDB** in C++;
- data is stored in **Parquet**;
- data is exchanged through **Apache Arrow**;
- PostgreSQL protocol compatibility is provided by **riffq**, written in Rust.

## Where can ModiTopDB be useful to me?

ModiTopDB is for you if you have a lot of tabular data and want to work with it through SQL — from familiar clients and without building your own server-side plumbing.

You get one server that you can connect to with familiar SQL tools, load data into through an API, and store that data in Parquet. You do not have to assemble DuckDB, a catalog, permissions, sessions and a loader yourself.

Typical scenarios:

- **Analytics and BI.** You need to build reports and dashboards over large tables and connect from psql, DBeaver, SQLAlchemy, Superset, Power BI and other PostgreSQL-compatible tools.
- **Parquet data.** You already have Parquet files, or you want to store analytical tables in Parquet while getting a catalog, permissions and SQL access.
- **Large-volume loading.** Data comes from Python, Spark, Kafka or ETL pipelines; it can be loaded through Arrow Flight instead of writing your own loader.
- **Python applications and pipelines.** You want to embed an analytical database into a service, internal tool or Airflow pipeline.
- **Exploratory work.** You need filters, joins and aggregations over large tables through SQL without setting up a separate cluster.

Another scenario is **looking for open alternatives to proprietary corporate solutions**. If a company wants to reduce its dependence on a proprietary analytical platform, ModiTopDB can be considered an open and free alternative: the code is available for review, the license permits commercial use, and the build can be adapted to your requirements.

In short: if you need an **analytical SQL database for large tabular datasets**, rather than a PostgreSQL replacement for everyday transactions, ModiTopDB is worth considering.

### Example: heavy Power BI reports

One practical scenario is heavy Power BI reports.

In classic Import mode, Power BI loads data into its own analytical model — the built-in Power BI engine (VertiPaq, an Analysis Services technology) — and performs a significant part of heavy processing inside the report and that model. A large report may require a lot of memory and resources to prepare the model, refresh data and recalculate visuals.

With ModiTopDB you can take a different approach: prepare and aggregate data in the database in advance, then connect Power BI in **DirectQuery** mode through the PostgreSQL-compatible interface. Power BI then mostly generates SQL queries and displays results, while heavy filtering and aggregation run on the ModiTopDB server using DuckDB and Parquet. The report itself does not need to store and recalculate the entire heavy dataset.

What this gives you:

- heavy analytical processing is moved out of Power BI onto the server;
- requirements for the Power BI model and for refreshing imported data are reduced;
- the load becomes more predictable and manageable: it is concentrated on the ModiTopDB server and can be measured, planned and limited;
- the same prepared data can be reused across multiple reports.

Limitations: DirectQuery is not a magic button. You need to watch query latency, Parquet layout and aggregates, the number of visuals and concurrent users; some DAX calculations may still be performed on the Power BI side. The data layer and aggregates should be designed for real reports.

## When is it not a good fit?

- as a PostgreSQL replacement for OLTP workloads with many small transactions;
- for frequent single-row INSERT/UPDATE/DELETE operations and strict transactional scenarios;
- for systems that need built-in horizontal scaling, distribution and automatic failover: these are not available yet, although fault tolerance can be built independently (see the question below);
- if you have orders of magnitude more than a billion rows: at such volumes it is better to look toward horizontal scaling.

ModiTopDB is currently in beta: the API, catalog schema and storage format may change before 1.0. This should be taken into account in advance for production scenarios.

## Why not ClickHouse?

ClickHouse is a strong analytical DBMS, but it was originally designed as a big-data and high-load analytics solution. This gives high speed on large volumes, but it comes with many nuances: its own SQL dialect, MergeTree, memory and thread settings, clusters and replication, data update behavior and maintenance.

For simple reporting this may be overkill: such a stack is harder to deploy, maintain and learn. ModiTopDB is simpler in this respect: a PostgreSQL-compatible interface, familiar SQL clients, one server, Parquet storage and fewer specialized settings.

There is another practical difference — the cost of change. ClickHouse is a huge project with a large monolithic codebase: even a small change requires diving into its internals, and maintaining your own fork can be difficult. ModiTopDB is smaller and simpler, making it easier to adapt — including with AI, as described above.

This does not mean ClickHouse is bad. If you have truly huge data volumes and need maximum speed for heavy analytics, it may be the right choice. ModiTopDB is simpler when what matters is a quick start, familiar SQL tools and maintenance without diving into big-data platform specifics.

## Why Flight SQL?

Arrow Flight SQL is a more modern data transfer protocol built around columnar Apache Arrow and analytical workloads. Unlike older row-based formats such as PostgreSQL wire, it transfers data in columnar form and is better suited to large result sets and batch data loading.

Flight SQL is currently the primary protocol in ModiTopDB: loading, reads, health checks and the main API go through it. The PostgreSQL protocol is supported for compatibility with familiar tooling — psql, DBeaver, JDBC/pgJDBC, BI tools and other applications that can speak PostgreSQL.

So ModiTopDB has two paths:

- **Flight SQL** — the primary path for high-performance analytical work and columnar data exchange;
- **PostgreSQL wire** — a bridge to existing SQL tools and clients.

## How does ModiTopDB scale?

At the current stage, ModiTopDB assumes **vertical scaling only**: increasing the resources of a single server — CPU, memory and fast disk. Horizontal scaling and a distributed cluster are not available yet.

In the future, a separate project built on top of ModiTopDB may appear for horizontal scaling. But this is a possible direction of development, not a current capability. When planning production workloads, assume the resources of one server.

Practical guidelines:

- For tables larger than a billion rows (especially if they are not very wide), **partitioning** is recommended. This is a guideline, not a hard limit: partitioning helps split data into manageable parts and simplifies work with large tables. If the data is orders of magnitude larger than a billion rows, look toward horizontal scaling.
- ModiTopDB can be deployed on **HDD drives**. In analytical workloads, the main load is sequential reads of large data volumes rather than random reads, which hit HDDs hardest. Therefore HDD can be a reasonable choice: you can save on disk cost without a severe speed drop.

## What about fault tolerance?

Currently ModiTopDB has no built-in distributed cluster or automatic failover. But fault tolerance can be implemented independently using directory replication solutions.

For example, you can replicate the ModiTopDB data directory (catalog, WAL, Parquet files and state files) to a standby server, and start ModiTopDB on the copy if a failure occurs. File-system and directory replication solutions, snapshots and ordinary backup tools can be used for this.

Important:

- this is not an "HA button": you need to think through copy consistency, the switchover procedure and recovery verification;
- two active servers must not run on the same directory at the same time;
- RPO and RTO depend on the chosen solution: how much data you can afford to lose and how quickly you need to get back to work;
- after switchover, verify the catalog, data and service state.

Built-in automatic failover and distributed transactions are not included in the current version.

## How easy is it to customize ModiTopDB for my needs?

Almost all of the project is written with AI, and it can also be developed or adapted with AI.

The codebase is split into understandable parts: the Python layer handles the catalog, SQL, sessions and API; DuckDB handles analytics; Parquet handles storage; Arrow handles data exchange. Therefore you can give an AI agent the project documentation and source code and assign a task.

For example, if you use an old Spark version for which ModiTopDB has no ready connector, you can give an AI agent the documentation and source code — and it can write a draft connector. Roughly, this may take about an hour. This is an illustration of speed, not a guaranteed timeframe: the result must be checked with tests, reviewed and run on a real test host.

This does not mean that anyone without preparation can safely rewrite the core. But for connectors, integrations, CLI/API wrappers and application-level changes, the barrier to entry is noticeably lower.

**Bottom line:** ModiTopDB is not only a ready-made database, but also a platform that can be adapted to your stack relatively quickly with AI.

## Is it free? Can I review the code and build my own version?

Yes. ModiTopDB is free, and its source code is open — the project is distributed under the Apache 2.0 license.

This gives you several practical options:

- **Security review.** You can inspect the source yourself or have your security team do it — you do not have to take black-box behavior on trust. This makes review easier, but it does not replace a full security audit.
- **Custom builds.** You can build the project from source and adapt it: change behavior, add the connector you need, remove unnecessary components or prepare your own configuration.
- **Control over the stack.** If you need a change or a fix, you can make it in the code and use it in your own build without waiting for an official release.
- **Commercial use.** The Apache 2.0 license permits use in commercial tasks, subject to its conditions.

Another customization example is GPU. If the server has a GPU, you can build or connect a CUDA-compatible DuckDB build and replace the standard engine in your project build. Analytical queries can then run on the GPU — effectively giving you an OLAP engine that runs on GPU.

This is not a ready-made button in the standard distribution: you need a compatible build, type and query-plan checks, and tests on your hardware. But this scenario shows well why the project has open source code and supports custom builds: the execution engine can be replaced with the one that best fits your infrastructure.

Important: your own build and its changes are your responsibility; this does not replace official support and does not guarantee compatibility with future versions. The project is in beta, so before production use you should allow time for testing and maintaining your build.
