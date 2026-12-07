-- Views, grants and strict view permissions.
-- Run as a superuser. Change the database/user names for a shared server.
CREATE DATABASE view_demo;
\connect view_demo
CREATE SCHEMA sales;
CREATE TABLE sales.orders AS
SELECT * FROM (VALUES (1, 10.0), (2, 20.0), (3, 30.0))
       AS t(order_id, amount);
CREATE VIEW sales.order_totals AS
SELECT amount, amount * 2 AS doubled FROM sales.orders;

CREATE USER view_alice WITH PASSWORD 'initial-password';
-- view_alice must change the password on first login:
-- ALTER USER current_user WITH PASSWORD 'new-password';

-- A view grant alone is not enough: the caller also needs the base table.
GRANT SELECT ON VIEW sales.order_totals TO view_alice;
-- SELECT * FROM sales.order_totals;  -- would fail with 42501 for base table

GRANT SELECT ON TABLE sales.orders TO view_alice;
-- Now view_alice can use the view.

-- Revoke the base table and the view completes the lifecycle.
REVOKE SELECT ON TABLE sales.orders FROM view_alice;
REVOKE SELECT ON VIEW sales.order_totals FROM view_alice;
