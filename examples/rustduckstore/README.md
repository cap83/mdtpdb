# RustDuckStore demo database

RustDuckStore is a fictional online store used for MDTPDB demos, tooling
examples and local experiments. The data is generated deterministically from a
seed; it contains no real customers, orders or web traffic.

The demo has a core **sales** dataset and an optional **web analytics** dataset:

- sales: customers, products, orders, order items and returns;
- web analytics: page/search/cart/purchase events with session and device data.

## Requirements

- a running MDTPDB server;
- a PostgreSQL driver for Python: `pip install "psycopg[binary]"`;
- the project environment (or installed packages): `mdtpdb-client`, `pyarrow`
  and `numpy`.

From this repository use `.venv`:

```powershell
.\.venv\Scripts\python.exe examples\rustduckstore\load_demo.py --help
```

## Load

The default connection settings match a direct server on PostgreSQL `5432` and
Flight `8815`. For the repository `docker-compose.yml`, use ports `55432` and
`58815`.

```powershell
.\.venv\Scripts\python.exe examples\rustduckstore\load_demo.py `
    --reset --with-web-events
```

For a remote server, pass the connection details:

```powershell
.\.venv\Scripts\python.exe examples\rustduckstore\load_demo.py `
    --pg-host 192.168.0.147 --pg-port 55450 `
    --flight-uri grpc://192.168.0.147:58850 `
    --user admin --password '***' `
    --reset --with-web-events
```

Without `--with-web-events` only the sales schema is created. `--reset` drops
and recreates the `rustduckstore` database; omit it to reload the tables in
place. The loader uses psycopg for DDL and Arrow Flight for bulk data. It
truncates the partitioned web-events table before appending because Flight
overwrite is intentionally unsupported for partitioned tables.

Useful options:

- `--scale 0.1` — quick smoke-scale dataset;
- `--scale 2` — larger dataset for benchmarks;
- `--seed 2025` — change the synthetic data;
- `--database rustduckstore` — override the database name;
- `--admin-database main` — database used for `CREATE/DROP DATABASE`.

At `--scale 1` the default dataset has about 3k customers, 400 products, 30k
orders, 90k order items, 3.1k returns and 200k web events. The web events are
loaded into a RANGE-partitioned table (`web.page_events`, one automatic monthly
partition per month in 2025).

## Schema

### `sales`

| Table | Contents |
|---|---|
| `customers` | customer profile, country/city, segment, signup date |
| `products` | SKU, name, category/subcategory, price and cost |
| `orders` | customer, order date/time, status, channel, shipping country |
| `order_items` | line items, quantity, unit price, discount, line total |
| `returns` | returned lines, return date, reason and refund amount |

### `web` (optional)

| Table | Contents |
|---|---|
| `page_events` | event time/date, customer (0 = anonymous), session, type, page, product, device, country, referrer |

The event table is partitioned by `event_date` with a monthly interval.

### `analytics` views

- `analytics.monthly_revenue` — completed monthly revenue, orders and units;
- `analytics.product_performance` — units and revenue by product;
- `analytics.customer_value` — orders, lifetime revenue and last order date;
- `analytics.web_funnel` — event counts, sessions and customers (web demo only).

## Query examples

Connect with psql:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/rustduckstore?sslmode=disable"
```

Or run the sample file:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/rustduckstore?sslmode=disable" \
     -f examples/rustduckstore/queries.sql
```

Some example questions:

```sql
-- monthly revenue
SELECT * FROM analytics.monthly_revenue ORDER BY month;

-- top products
SELECT * FROM analytics.product_performance ORDER BY revenue DESC LIMIT 10;

-- web funnel (only with --with-web-events)
SELECT * FROM analytics.web_funnel ORDER BY events DESC;

-- monthly partition visibility
SELECT * FROM mdp.table_partitions WHERE table_name = 'page_events';
```

`queries.sql` also contains category revenue, customer value, return-rate,
channel, top-page and session-path examples.

## Scenarios

The scenario scripts are in `scenarios/` and use the current MDTPDB tools:
psycopg for SQL/DDL and Arrow Flight for bulk data. Connection flags are the
same as for `load_demo.py`; examples below use local defaults.

### 1. Load a new closed month

`source/2026-01/` is a synthetic closed-month CSV export with orders, order
items, returns and optional page events.

```powershell
.\.venv\Scripts\python.exe examples\rustduckstore\scenarios\load_month.py `
    --month 2026-01
```

The loader validates CSV headers and dates, rejects rows outside the requested
month, and appends the month over Flight. Each table gets a deterministic
`request_id` such as `rustduckstore:2026-01:sales.orders`, so retries of the same
closed month are idempotent. Use `--dry-run` to validate without loading.
`orders.csv` and `order_items.csv` are required; `returns.csv` and
`page_events.csv` are optional. Source files must use the column names from the
demo DDL.

### 2. Analytics

```powershell
.\.venv\Scripts\python.exe examples\rustduckstore\scenarios\analytics_report.py `
    --month 2026-01 --top 5
```

The report prints the last 12 months of revenue, selected-month category and
channel revenue, top products, return rates and the web funnel when the web
dataset exists. Without `--month` it uses the latest month in `sales.orders`.

### 3. Retire old data

```powershell
.\.venv\Scripts\python.exe examples\rustduckstore\scenarios\retire_old_data.py `
    --before-month 2025-02 --dry-run
```

`--before-month 2025-02` removes data from 2025-01. Sales tables are regular
managed tables in this demo, so old rows are removed through permanent DML with
`WAIT`; `web.page_events` is monthly RANGE-partitioned, so its old month is
removed with `ALTER TABLE ... DROP PARTITION`. The script deletes returns, then
order items, then orders, and prints remaining old counts.

Remove `--dry-run` to apply the deletion. The 2026-01 fixture plus this
retirement leaves a 12-month rolling demo (2025-02 through 2026-01).

### Convenience gaps found while building these scenarios

- There is no server-side CSV ingestion/`COPY` or CSV external table: CSV must
  be parsed client-side and sent as Arrow, as these scripts do.
- Parameterized `SELECT` through psycopg currently fails for user tables with
  the server error about missing prepared-statement parameters; the scenario
  scripts use validated date literals. This must be fixed before SQLAlchemy
  Core/dbt can be certified.
- Sales fact tables are not partitioned, so retention uses DML deletes. For a
  production warehouse, monthly partitioning of `orders`, `order_items` and
  `returns` would make retention a partition drop.
- Flight `request_id` gives per-load idempotency, but there is no load-history
  view/CLI showing month, source checksum, job status and rows loaded.
- `load_month.py` materializes one CSV per table in memory; a large month
  should be loaded in batches.

## Notes

- All data is synthetic and deterministic for a given seed.
- The demo is a normal MDTPDB database; it does not install extensions or
  change server configuration.
- `--reset` is destructive only for the demo database. Do not point the loader
  at a database you want to keep.
- Flight does not execute DDL, so this loader uses the PostgreSQL port for
  database/schema/table/view creation and the Flight port for data.
