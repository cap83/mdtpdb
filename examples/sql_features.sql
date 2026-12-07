-- DuckDB SQL features that pass through MDTPDB's rewrite layer.
-- Run in any database; uses session temporary tables only.
CREATE TEMP TABLE feat_orders AS
SELECT * FROM (VALUES
  (1, 10.0, 'paid', TIMESTAMP '2026-01-01 10:00:00'),
  (2, 20.0, 'paid', TIMESTAMP '2026-01-02 10:00:00'),
  (3, 30.0, 'new',  TIMESTAMP '2026-01-03 10:00:00'),
  (4, 40.0, 'cancelled', TIMESTAMP '2026-01-04 10:00:00')
) AS t(order_id, amount, status, sold_at);

CREATE TEMP TABLE feat_tasks AS
SELECT * FROM (VALUES (100, 1), (101, 2)) AS t(task_id, order_id);

-- CTE + window function + QUALIFY.
WITH ranked AS (
  SELECT order_id, amount, status,
         row_number() OVER (PARTITION BY status ORDER BY amount DESC) AS rn
  FROM feat_orders
)
SELECT order_id, status
FROM ranked
WHERE rn = 1
QUALIFY row_number() OVER (ORDER BY order_id) = 1;

-- SEMI JOIN / ANTI JOIN.
SELECT count(*) FROM feat_orders o
SEMI JOIN feat_tasks t USING (order_id);
SELECT count(*) FROM feat_orders o
ANTI JOIN feat_tasks t USING (order_id);

-- UNNEST and a list/struct literal.
SELECT unnest([1, 2, 3]) AS x;
SELECT {'answer': 42} AS payload;

-- DuckDB PIVOT.
SELECT * FROM (
  PIVOT feat_orders ON status USING sum(amount)
);
