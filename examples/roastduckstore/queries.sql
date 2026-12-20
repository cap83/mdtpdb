-- Copyright 2026 Anton Kocherin
-- SPDX-License-Identifier: Apache-2.0
--
-- Sample analytical queries for the RoastDuckStore Kimball demo database.
-- Connect to the roastduckstore database first.
--
--   psql "postgresql://admin:secret@127.0.0.1:55432/roastduckstore?sslmode=disable" \
--        -f examples/roastduckstore/queries.sql

-- 1. Monthly completed revenue and order count.
SELECT *
FROM analytics.monthly_revenue
ORDER BY month;

-- 2. Revenue by product category.
SELECT
    p.category,
    ROUND(SUM(f.net_revenue), 2) AS revenue,
    SUM(f.quantity) AS units
FROM dwh.fact_sales AS f
JOIN dwh.dim_product AS p ON p.product_sk = f.product_sk
GROUP BY p.category
ORDER BY revenue DESC;

-- 3. Top 10 products by completed revenue.
SELECT *
FROM analytics.product_performance
ORDER BY revenue DESC
LIMIT 10;

-- 4. Top 10 customers by lifetime completed revenue.
SELECT *
FROM analytics.customer_value
ORDER BY revenue DESC NULLS LAST
LIMIT 10;

-- 5. Return rate by category.
WITH ordered AS (
    SELECT
        p.category,
        COUNT(DISTINCT f.order_id) AS ordered_orders
    FROM dwh.fact_sales AS f
    JOIN dwh.dim_product AS p ON p.product_sk = f.product_sk
    GROUP BY p.category
),
returned AS (
    SELECT
        p.category,
        COUNT(DISTINCT r.return_id) AS returns
    FROM dwh.fact_returns AS r
    JOIN dwh.dim_product AS p ON p.product_sk = r.product_sk
    GROUP BY p.category
)
SELECT
    o.category,
    COALESCE(r.returns, 0) AS returns,
    o.ordered_orders,
    ROUND(100.0 * COALESCE(r.returns, 0) / NULLIF(o.ordered_orders, 0), 2)
        AS return_per_100_orders
FROM ordered AS o
LEFT JOIN returned AS r ON r.category = o.category
ORDER BY return_per_100_orders DESC;

-- 6. Order count and revenue by acquisition channel.
SELECT *
FROM analytics.channel_performance
ORDER BY revenue DESC;

-- 7. Web funnel (only when loaded with --with-web-events).
SELECT *
FROM analytics.web_funnel
ORDER BY events DESC;

-- 8. Top viewed pages (only when web events are loaded).
SELECT
    p.page_path,
    COUNT(*) AS page_views,
    COUNT(DISTINCT f.session_id) AS sessions
FROM dwh.fact_page_events AS f
JOIN dwh.dim_page AS p ON p.page_sk = f.page_sk
JOIN dwh.dim_event_type AS et ON et.event_type_sk = f.event_type_sk
WHERE et.event_type = 'page_view'
GROUP BY p.page_path
ORDER BY page_views DESC
LIMIT 10;

-- 9. Example session path: the most active session in the demo.
WITH busiest AS (
    SELECT session_id
    FROM dwh.fact_page_events
    GROUP BY session_id
    ORDER BY COUNT(*) DESC
    LIMIT 1
)
SELECT
    f.event_time,
    et.event_type,
    p.page_path,
    f.product_sk,
    d.device
FROM dwh.fact_page_events AS f
JOIN busiest AS b ON b.session_id = f.session_id
JOIN dwh.dim_event_type AS et ON et.event_type_sk = f.event_type_sk
JOIN dwh.dim_page AS p ON p.page_sk = f.page_sk
JOIN dwh.dim_device AS d ON d.device_sk = f.device_sk
ORDER BY f.event_time;

-- 10. Monthly partition visibility for fact tables.
SELECT table_name, partition_name, rows, file_count, file_bytes
FROM mdp.table_partitions
WHERE database_name = 'roastduckstore'
  AND table_name IN ('fact_sales', 'fact_returns', 'fact_page_events')
ORDER BY table_name, partition_name;
