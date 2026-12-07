-- Cross-database query example.
-- Run as a superuser on a fresh test server. The two databases are created
-- once; do not run CREATE DATABASE again on an existing catalog.
CREATE DATABASE cross_a;
CREATE DATABASE cross_b;

\connect cross_a
CREATE SCHEMA sales;
CREATE TABLE sales.orders AS
SELECT * FROM (VALUES (1, 'alpha'), (2, 'alpha'), (3, 'alpha'))
       AS t(order_id, source);

\connect cross_b
CREATE SCHEMA sales;
CREATE TABLE sales.orders AS
SELECT * FROM (VALUES (1, 'beta'), (2, 'beta'), (4, 'beta'))
       AS t(order_id, source);

\connect cross_a
-- Three-part names can join tables in different databases.
SELECT a.order_id, a.source AS a_source, b.source AS b_source
FROM cross_a.sales.orders a
JOIN cross_b.sales.orders b USING (order_id)
ORDER BY a.order_id;
