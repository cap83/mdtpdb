# Use cases

MDTPDB is an analytical database, not an OLTP replacement. These scenarios show
where it fits and which limitations matter.

## 1. A simple database for analysts

**Scenario:** a small team needs one place for analytical tables, ad-hoc SQL
and access from familiar tools, without operating a full PostgreSQL cluster.

**Setup:**

```bash
docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=change-me \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:0.1.10
```

Create a database and grant access (as a superuser):

```sql
CREATE DATABASE analytics;
GRANT CONNECT ON DATABASE analytics TO analyst;
```

Users are currently provisioned through the environment, not `CREATE USER`:
start/restart the server with `MDTPDB_USER=analyst`,
`MDTPDB_PASSWORD=change-me` (and optionally `MDTPDB_SUPERUSER=0`), then grant
the privileges. The bootstrap user is created in the catalog if it does not
exist yet.

Analysts connect with psql or DBeaver:

```bash
psql "host=127.0.0.1 port=55432 dbname=analytics user=analyst"
```

```sql
SELECT * FROM events LIMIT 10;

CREATE TEMP TABLE top_customers AS
SELECT customer_id, sum(amount) AS revenue
FROM sales
GROUP BY customer_id
ORDER BY revenue DESC
LIMIT 10;

SELECT * FROM top_customers;
```

**Why it fits:** PostgreSQL wire, per-session DuckDB, resource limits, grants
and temporary tables. Analysts do not manage DuckDB files or parquet paths.

**Limits:** permanent tables are read-only for SQL clients; load them through
Arrow Flight or promote a temporary table. Catalog-table joins and some exotic
syntax are limited by the PG frontend (see the SQL reference); use a wide mart
or `mdtpdb_query('<sql>')` when needed.

## 2. Read parquet folders from S3 with PostgreSQL tools

**Scenario:** data lands as parquet prefixes in S3/MinIO, and analysts want to
browse/query them from DBeaver using the PostgreSQL driver.

**Setup:** enable S3 on the server (credentials stay server-side):

```yaml
s3:
  enabled: true
  region: eu-central-1
  endpoint: ""              # MinIO: http://minio:9000
  access_key_id: ""
  secret_access_key: ""
  url_style: vhost          # path for MinIO
  use_ssl: true
  install_extension: true
```

Register a prefix as a read-only external table:

```sql
CREATE EXTERNAL TABLE events_s3
STORED AS PARQUET
LOCATION 's3://my-bucket/events/';
```

In DBeaver create a PostgreSQL connection to MDTPDB (host, port `55432`,
database, user/password, SSL as configured). The table then appears like a
normal PostgreSQL table:

```sql
SELECT event_type, count(*)
FROM events_s3
GROUP BY event_type;
```

**Why it fits:** DBeaver, psql, BI tools and `psycopg` can read S3 parquet
without S3 SDK code; DuckDB `httpfs` handles range reads and schema inference.

**Limits:** external S3 tables are read-only; MDTPDB does not ingest, compact or
delete S3 objects. S3 credentials are server-wide, not per user. Catalog joins
have the usual PG-frontend limitation; for complex joins use a wide external
table, a temporary table, or `mdtpdb_query('<sql>')`.

## 3. Publish marts for reports (for example Superset)

**Scenario:** analytics engineers publish a wide, read-only mart; Superset
connects through PostgreSQL and builds charts/dashboards.

**Build the mart:**

Prefer a single wide table so BI tools do not need joins:

```sql
CREATE TEMP TABLE sales_mart_tmp AS
SELECT customer_id, region, category, sum(amount) AS revenue
FROM sales
GROUP BY customer_id, region, category;

CREATE TABLE sales_mart AS SELECT * FROM sales_mart_tmp;
```

For a mart assembled outside the SQL path, load it with Arrow Flight:

```python
from mdtpdb.protocols.flight_client import MdtpFlightClient

client = MdtpFlightClient("grpc://127.0.0.1:8815")
client.login(user="admin", password="change-me", database="analytics")
client.put(mart_table, "sales_mart", database="analytics", mode="overwrite")
client.logout()
```

Grant read-only access:

```sql
GRANT SELECT ON TABLE sales_mart TO analyst;
```

In Superset, add a PostgreSQL database:

```
postgresql+psycopg2://analyst:change-me@mdtpdb.example.com:55432/analytics?sslmode=require
```

If the server uses a private CA, configure the Superset/psycopg2 root
certificate (`sslrootcert`) and use `sslmode=verify-full`. Use a dedicated
read-only user.

**Why it fits:** Superset talks PostgreSQL; marts are ordinary catalog tables;
DuckDB serves aggregates quickly; grants keep the reporting user read-only.

**Limits:** no transactions/OLTP; keep Superset metadata in its own database,
not in MDTPDB. Complex joins and some PostgreSQL-specific SQL may need a wide
mart or `mdtpdb_query`. Use separate marts for large dashboards rather than
joining many catalog tables per chart.

## Choosing a shape

| Need | Recommended |
|---|---|
| Ad-hoc analysis by a small team | managed tables + temporary tables |
| Query existing S3 parquet | read-only external table |
| BI dashboards | one wide mart per domain, `SELECT` only |
| ETL/upstream data | build outside MDTPDB, load via Flight |
| Source of truth | keep upstream; MDTPDB is a serving/analytics layer |
