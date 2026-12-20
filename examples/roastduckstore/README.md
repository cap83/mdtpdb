# RoastDuckStore demo database

RoastDuckStore (literally a roast-duck shop) is a fictional online store used
for MDTPDB demos, tooling examples and local experiments. The data is generated
deterministically from a seed; it contains no real customers, orders or web
traffic.

The demo now uses a small **Kimball star schema**:

- `staging`: raw orders, order items, returns and optional web events, with
  load provenance columns (`_load_id`, `_load_seq`, `_loaded_at`, `_row_no`);
- `dwh`: dimensions and monthly partitioned fact tables;
- `analytics`: views over the star schema;
- `etl`: `load_runs` ledger for successful monthly ETL runs.

## Requirements

- a running MDTPDB server;
- a PostgreSQL driver for Python: `pip install "psycopg[binary]"`;
- the project environment (or installed packages): `mdtpdb-client`, `pyarrow`
  and `numpy`.

From this repository use `.venv`:

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\load_demo.py --help
```

## Load and reset

The default connection settings match a direct server on PostgreSQL `5432` and
Flight `8815`. For the repository `docker-compose.yml`, use ports `55432` and
`58815`.

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\load_demo.py `
    --reset --with-web-events
```

`--reset` drops and recreates the entire demo database. Without `--reset`, the
script recreates the `staging`, `dwh`, `analytics` and `etl` schemas in the
existing database and removes the legacy `sales`/`web` schemas from earlier
demo versions. Either form gives a clean starting state.

For a remote server:

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\load_demo.py `
    --pg-host 192.168.0.147 --pg-port 55450 `
    --flight-uri grpc://192.168.0.147:58850 `
    --user admin --password '***' `
    --reset --with-web-events
```

Useful options:

- `--scale 1` — default; required for the included 2026-01 CSV fixture because
  it references all 3,000 customers and 400 products;
- `--with-web-events` — add web dimensions and `fact_page_events`;
- `--seed 2025` — change the synthetic data;
- `--database roastduckstore` — override the database name;
- `--admin-database main` — database used for `CREATE/DROP DATABASE`.

At `--scale 1` the initial 2025 data has about 3,000 customers, 400 products,
30,000 orders, 90,000 order items, 3,100 returns and 200,000 web events.

## Schema

### `staging` (raw, unpartitioned)

| Table | Contents |
|---|---|
| `customers` | customer profile, country, city, segment, signup date |
| `products` | SKU, name, category/subcategory, price and cost |
| `orders` | customer, order date/time, status, channel, shipping country |
| `order_items` | line items, quantity, unit price, discount, line total |
| `returns` | returned lines, return date, reason and refund amount |
| `page_events` | optional web events |

All staging tables carry `_load_id`, `_load_seq`, `_loaded_at` and `_row_no`.
The monthly ETL uses the last two columns as deterministic dedup tie-breakers.
`page_events` exists only when bootstrapped with `--with-web-events`.

### `dwh` dimensions

- `dim_date` — date key, full date, year/quarter/month, weekday, weekend;
- `dim_customer` — customer key and natural id, email, name, country, segment;
- `dim_product` — product key and natural id, SKU, name, category, prices;
- `dim_country`, `dim_channel`, `dim_return_reason`;
- optional web dimensions: `dim_event_type`, `dim_device`, `dim_page`,
  `dim_referrer`.

Unknown members use key `0`; the demo uses Type-1 current-snapshot dimensions.

### `dwh` facts (monthly RANGE partitions)

| Fact | Grain | Partition key |
|---|---|---|
| `fact_sales` | one completed order line | `order_date` |
| `fact_returns` | one return line | `return_date` |
| `fact_page_events` | one web event | `event_date` |

`fact_sales` includes quantity, unit price, discount, net revenue, cost and
margin. `fact_returns` includes refund amount and return reason.
`fact_page_events` includes session, customer/product keys and web dimension
keys.

### `analytics` views

- `analytics.monthly_revenue` — completed monthly revenue, orders, units, margin;
- `analytics.product_performance` — units, revenue and margin by product;
- `analytics.customer_value` — orders, lifetime revenue and last order date;
- `analytics.channel_performance` — orders and revenue by channel;
- `analytics.return_rate` — monthly returns and refund amount;
- `analytics.web_funnel` — event counts, sessions and customers (web demo only).

### `etl.load_runs`

Successful monthly ETL runs append a row with month, mode, load id, timestamps,
source/clean row counts and `duplicates_removed`. Rows from earlier failed
attempts are intentionally not recorded; inspect the staging/clean tables for
diagnostics.

## Scenario 1: monthly stage → transform → partition swap

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\scenarios\load_month.py `
    --month 2026-01
```

Default mode is `merge`, which is safe for late-arriving data:

1. each CSV is validated and loaded into `staging` with load metadata;
2. server-side SQL deduplicates raw rows by business key; the included
   `order_items.csv` deliberately contains five duplicate rows;
3. SQL joins the Kimball dimensions and writes unpartitioned clean buffers
   `staging.fact_sales_clean`, `staging.fact_returns_clean` and
   `staging.fact_page_events_clean`;
4. validation checks grain uniqueness, null/out-of-month dates, unknown
   dimension keys and invalid measures;
5. existing monthly partitions are replaced with `EXCHANGE`; new partitions
   are created with `ATTACH`;
6. the buffers are truncated (unless `--keep-stage`) and the run is recorded in
   `etl.load_runs`.

The 2026-01 source has 2,500 orders, 7,450 order-item rows (5 duplicates),
257 returns and 18,000 web events. For `fact_returns`, the bootstrap includes
124 late returns dated 2026-01 from 2025 orders. `merge` preserves them; a
`--mode replace` run treats the source as a complete monthly snapshot and
therefore keeps only the 257 source returns. Use `--mode replace` only when
the source really is complete for the month. `--reset-month` also removes the
existing month partitions, so it discards those late returns as well; use it
only for an explicit restart of that month.

Useful options:

- `--mode replace` — full monthly snapshot replacement;
- `--reset-month` — drop the month's target fact partitions and clean buffers
  before loading (useful to start that month over);
- `--keep-stage` — keep raw/clean buffers for inspection;
- `--dry-run` — read and validate CSV, no database changes.

For a full clean start, use `load_demo.py --reset`; for restarting just one
month, use `load_month.py --reset-month`.

## Scenario 2: analytics

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\scenarios\analytics_report.py `
    --month 2026-01 --top 5
```

The report prints the last 12 months of revenue, selected-month category,
product and channel revenue, returns by category and the web funnel when the
web dataset exists. Without `--month` it uses the latest month in
`dwh.fact_sales`.

## Scenario 3: retire old data

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\scenarios\retire_old_data.py `
    --before-month 2025-02 --dry-run
```

All facts are partitioned by month, so retention drops old partitions for
`fact_sales`, `fact_returns` and (when present) `fact_page_events`. Dimensions
and the staging layer are not changed. Remove `--dry-run` to apply the drop.

## Query examples

Connect with psql:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/roastduckstore?sslmode=disable"
```

Or run the sample file:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/roastduckstore?sslmode=disable" \
     -f examples/roastduckstore/queries.sql
```

Some example questions:

```sql
-- monthly revenue
SELECT * FROM analytics.monthly_revenue ORDER BY month;

-- top products
SELECT * FROM analytics.product_performance ORDER BY revenue DESC LIMIT 10;

-- web funnel (only with --with-web-events)
SELECT * FROM analytics.web_funnel ORDER BY events DESC;

-- monthly fact partition visibility
SELECT table_name, partition_name, rows, file_bytes
FROM mdp.table_partitions
WHERE database_name = 'roastduckstore'
  AND table_name IN ('fact_sales', 'fact_returns', 'fact_page_events')
ORDER BY table_name, partition_name;
```

## Convenience gaps found while building the demo

- There is no server-side CSV ingestion/`COPY` or CSV external table: CSV must
  be parsed client-side and sent as Arrow.
- Parameterized `SELECT` through psycopg currently fails for user tables with
  the server error about missing prepared-statement parameters; the scenario
  scripts use validated date literals. This must be fixed before SQLAlchemy
  Core/dbt can be certified.
- There is no built-in ETL scheduler or automatic merge/upsert planner; this
  scenario uses explicit monthly rebuilds and (`merge` mode) a
  source-wins dedup union with the existing partition.
- `EXCHANGE` requires the source and target on one filesystem and an existing
  non-empty target partition; new months use `ATTACH`, which copies files.
- The initial `load_demo.py` builds facts with client-side Python and Flight;
  the monthly scenario uses server-side SQL transformation, so both paths are
  demonstrated.

## Notes

- All data is synthetic and deterministic for a given seed.
- The demo is a normal MDTPDB database; it does not install extensions or
  change server configuration.
- `--reset` is destructive only for the demo database. Do not point the loader
  at a database you want to keep.
- `--with-web-events` must be enabled for the 2026-01 page-events file;
  otherwise the ETL reports a missing web fact table before loading.
