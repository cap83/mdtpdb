-- Copyright 2026 Anton Kocherin`n-- SPDX-License-Identifier: Apache-2.0`n`n-- Sample analytical queries for the RustDuckStore demo database.
-- Connect to the rustduckstore database first.
--
--   psql "postgresql://admin:secret@127.0.0.1:55432/rustduckstore?sslmode=disable" \
--        -f examples/rustduckstore/queries.sql

-- 1. Monthly completed revenue and order count.
SELECT *
FROM analytics.monthly_revenue
ORDER BY month;

-- 2. Revenue by product category for completed orders.
SELECT
    p.category,
    ROUND(SUM(oi.line_total), 2) AS revenue,
    SUM(oi.quantity) AS units
FROM sales.order_items AS oi
JOIN sales.orders AS o ON o.order_id = oi.order_id
JOIN sales.products AS p ON p.product_id = oi.product_id
WHERE o.status = 'completed'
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
SELECT
    p.category,
    COUNT(DISTINCT r.return_id) AS returns,
    COUNT(DISTINCT oi.order_id) AS ordered_orders,
    ROUND(
        100.0 * COUNT(DISTINCT r.return_id)
        / NULLIF(COUNT(DISTINCT oi.order_id), 0),
        2
    ) AS return_per_100_orders
FROM sales.order_items AS oi
JOIN sales.products AS p ON p.product_id = oi.product_id
LEFT JOIN sales.returns AS r
    ON r.order_id = oi.order_id AND r.line_no = oi.line_no
GROUP BY p.category
ORDER BY return_per_100_orders DESC;

-- 6. Order count and revenue by acquisition channel.
SELECT
    o.channel,
    COUNT(DISTINCT o.order_id) AS orders,
    ROUND(SUM(oi.line_total), 2) AS revenue
FROM sales.orders AS o
JOIN sales.order_items AS oi ON oi.order_id = o.order_id
WHERE o.status = 'completed'
GROUP BY o.channel
ORDER BY revenue DESC;

-- 7. Web funnel (only when loaded with --with-web-events).
SELECT *
FROM analytics.web_funnel
ORDER BY events DESC;

-- 8. Top viewed pages (only when web events are loaded).
SELECT
    page_path,
    COUNT(*) AS page_views,
    COUNT(DISTINCT session_id) AS sessions
FROM web.page_events
WHERE event_type = 'page_view'
GROUP BY page_path
ORDER BY page_views DESC
LIMIT 10;

-- 9. Example session path: the most active session in the demo.
WITH busiest AS (
    SELECT session_id
    FROM web.page_events
    GROUP BY session_id
    ORDER BY COUNT(*) DESC
    LIMIT 1
)
SELECT
    e.event_time,
    e.event_type,
    e.page_path,
    e.product_id,
    e.device
FROM web.page_events AS e
JOIN busiest AS b ON b.session_id = e.session_id
ORDER BY e.event_time;
