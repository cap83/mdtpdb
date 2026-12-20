# RoastDuckStore CSV source fixture

`2026-01/` is a synthetic closed-month export used by the RoastDuckStore
scenario scripts. It is not real customer or traffic data.

| File | Rows | Contents |
|---|---:|---|
| `orders.csv` | 2,500 | one month of store orders |
| `order_items.csv` | 7,450 | order line items, including 5 intentional duplicate-key rows |
| `returns.csv` | 257 | returns for the month |
| `page_events.csv` | 18,000 | optional web page/search/cart/purchase events |

The order/customer/product IDs refer to the demo dimensions. The `orders.csv`
and `order_items.csv` files are required by `scenarios/load_month.py`;
`returns.csv` and `page_events.csv` are optional. The loader validates CSV
headers and rejects dates outside the requested month. The five duplicate
`order_items` rows are deliberate: the server-side ETL deduplicates them by
`(order_id, line_no)` before replacing the monthly fact partition.

The fixture is intentionally small enough to keep in git; for larger imports use
the same schema and stream the CSV through a batch loader.
