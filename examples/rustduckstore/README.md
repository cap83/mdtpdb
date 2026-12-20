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

## Notes

- All data is synthetic and deterministic for a given seed.
- The demo is a normal MDTPDB database; it does not install extensions or
  change server configuration.
- `--reset` is destructive only for the demo database. Do not point the loader
  at a database you want to keep.
- Flight does not execute DDL, so this loader uses the PostgreSQL port for
  database/schema/table/view creation and the Flight port for data.
