# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Kimball-star RoastDuckStore demo DDL and analytical views."""

from __future__ import annotations

STAGING_TABLES = {
    "customers": """
        CREATE TABLE staging.customers (
            customer_id BIGINT,
            email VARCHAR,
            first_name VARCHAR,
            last_name VARCHAR,
            country VARCHAR,
            city VARCHAR,
            segment VARCHAR,
            signup_date DATE,
            is_active BOOLEAN,
            _load_id VARCHAR,
            _load_seq BIGINT,
            _loaded_at TIMESTAMP,
            _row_no BIGINT
        )
    """,
    "products": """
        CREATE TABLE staging.products (
            product_id BIGINT,
            sku VARCHAR,
            name VARCHAR,
            category VARCHAR,
            subcategory VARCHAR,
            unit_price DOUBLE,
            unit_cost DOUBLE,
            launched_at DATE,
            is_active BOOLEAN,
            _load_id VARCHAR,
            _load_seq BIGINT,
            _loaded_at TIMESTAMP,
            _row_no BIGINT
        )
    """,
    "orders": """
        CREATE TABLE staging.orders (
            order_id BIGINT,
            customer_id BIGINT,
            order_date DATE,
            order_ts TIMESTAMP,
            status VARCHAR,
            channel VARCHAR,
            shipping_country VARCHAR,
            currency VARCHAR,
            _load_id VARCHAR,
            _load_seq BIGINT,
            _loaded_at TIMESTAMP,
            _row_no BIGINT
        )
    """,
    "order_items": """
        CREATE TABLE staging.order_items (
            order_id BIGINT,
            line_no INTEGER,
            product_id BIGINT,
            quantity INTEGER,
            unit_price DOUBLE,
            discount_pct DOUBLE,
            line_total DOUBLE,
            _load_id VARCHAR,
            _load_seq BIGINT,
            _loaded_at TIMESTAMP,
            _row_no BIGINT
        )
    """,
    "returns": """
        CREATE TABLE staging.returns (
            return_id BIGINT,
            order_id BIGINT,
            line_no INTEGER,
            product_id BIGINT,
            return_date DATE,
            reason VARCHAR,
            quantity INTEGER,
            refund_amount DOUBLE,
            _load_id VARCHAR,
            _load_seq BIGINT,
            _loaded_at TIMESTAMP,
            _row_no BIGINT
        )
    """,
    "page_events": """
        CREATE TABLE staging.page_events (
            event_id BIGINT,
            event_time TIMESTAMP,
            event_date DATE,
            customer_id BIGINT,
            session_id VARCHAR,
            event_type VARCHAR,
            page_path VARCHAR,
            product_id BIGINT,
            device VARCHAR,
            country VARCHAR,
            referrer VARCHAR,
            _load_id VARCHAR,
            _load_seq BIGINT,
            _loaded_at TIMESTAMP,
            _row_no BIGINT
        )
    """,
}

DIMENSION_TABLES = {
    "dim_date": """
        CREATE TABLE dwh.dim_date (
            date_key INTEGER,
            full_date DATE,
            year INTEGER,
            quarter INTEGER,
            month INTEGER,
            month_name VARCHAR,
            day_of_month INTEGER,
            day_of_week INTEGER,
            is_weekend BOOLEAN
        )
    """,
    "dim_country": """
        CREATE TABLE dwh.dim_country (
            country_sk BIGINT,
            country VARCHAR
        )
    """,
    "dim_channel": """
        CREATE TABLE dwh.dim_channel (
            channel_sk BIGINT,
            channel VARCHAR
        )
    """,
    "dim_return_reason": """
        CREATE TABLE dwh.dim_return_reason (
            reason_sk BIGINT,
            reason VARCHAR
        )
    """,
    "dim_customer": """
        CREATE TABLE dwh.dim_customer (
            customer_sk BIGINT,
            customer_id BIGINT,
            email VARCHAR,
            first_name VARCHAR,
            last_name VARCHAR,
            country_sk BIGINT,
            city VARCHAR,
            segment VARCHAR,
            signup_date DATE,
            is_active BOOLEAN
        )
    """,
    "dim_product": """
        CREATE TABLE dwh.dim_product (
            product_sk BIGINT,
            product_id BIGINT,
            sku VARCHAR,
            name VARCHAR,
            category VARCHAR,
            subcategory VARCHAR,
            unit_price DOUBLE,
            unit_cost DOUBLE,
            launched_at DATE,
            is_active BOOLEAN
        )
    """,
    "dim_event_type": """
        CREATE TABLE dwh.dim_event_type (
            event_type_sk BIGINT,
            event_type VARCHAR
        )
    """,
    "dim_device": """
        CREATE TABLE dwh.dim_device (
            device_sk BIGINT,
            device VARCHAR
        )
    """,
    "dim_page": """
        CREATE TABLE dwh.dim_page (
            page_sk BIGINT,
            page_path VARCHAR
        )
    """,
    "dim_referrer": """
        CREATE TABLE dwh.dim_referrer (
            referrer_sk BIGINT,
            referrer VARCHAR
        )
    """,
}

FACT_TABLES = {
    "fact_sales": """
        CREATE TABLE dwh.fact_sales (
            order_id BIGINT,
            line_no INTEGER,
            order_date DATE,
            order_ts TIMESTAMP,
            customer_sk BIGINT,
            product_sk BIGINT,
            channel_sk BIGINT,
            quantity INTEGER,
            unit_price DOUBLE,
            discount_pct DOUBLE,
            net_revenue DOUBLE,
            unit_cost DOUBLE,
            cost_amount DOUBLE,
            margin DOUBLE
        ) PARTITION BY RANGE (order_date)
    """,
    "fact_returns": """
        CREATE TABLE dwh.fact_returns (
            return_id BIGINT,
            order_id BIGINT,
            line_no INTEGER,
            return_date DATE,
            customer_sk BIGINT,
            product_sk BIGINT,
            reason_sk BIGINT,
            quantity INTEGER,
            refund_amount DOUBLE
        ) PARTITION BY RANGE (return_date)
    """,
    "fact_page_events": """
        CREATE TABLE dwh.fact_page_events (
            event_id BIGINT,
            event_time TIMESTAMP,
            event_date DATE,
            session_id VARCHAR,
            customer_sk BIGINT,
            product_sk BIGINT,
            event_type_sk BIGINT,
            device_sk BIGINT,
            page_sk BIGINT,
            referrer_sk BIGINT,
            country_sk BIGINT
        ) PARTITION BY RANGE (event_date)
    """,
}

DWH_TABLES = {
    **DIMENSION_TABLES,
    **FACT_TABLES,
}

LOAD_RUNS_DDL = """
    CREATE TABLE etl.load_runs (
        run_id VARCHAR,
        month VARCHAR,
        mode VARCHAR,
        load_id VARCHAR,
        status VARCHAR,
        started_at TIMESTAMP,
        finished_at TIMESTAMP,
        source_rows BIGINT,
        clean_rows BIGINT,
        duplicates_removed BIGINT,
        error VARCHAR
    )
"""

ANALYTICS_VIEWS = {
    "monthly_revenue": """
        CREATE VIEW analytics.monthly_revenue AS
        SELECT
            CAST(date_trunc('month', f.order_date) AS DATE) AS month,
            COUNT(DISTINCT f.order_id) AS orders,
            SUM(f.quantity) AS units,
            ROUND(SUM(f.net_revenue), 2) AS revenue,
            ROUND(SUM(f.margin), 2) AS margin
        FROM dwh.fact_sales AS f
        GROUP BY CAST(date_trunc('month', f.order_date) AS DATE)
    """,
    "product_performance": """
        CREATE VIEW analytics.product_performance AS
        SELECT
            p.product_id,
            p.name,
            p.category,
            SUM(f.quantity) AS units,
            ROUND(SUM(f.net_revenue), 2) AS revenue,
            ROUND(SUM(f.margin), 2) AS margin
        FROM dwh.fact_sales AS f
        JOIN dwh.dim_product AS p ON p.product_sk = f.product_sk
        GROUP BY p.product_id, p.name, p.category
    """,
    "customer_value": """
        CREATE VIEW analytics.customer_value AS
        SELECT
            c.customer_id,
            c.email,
            c.segment,
            COUNT(DISTINCT f.order_id) AS orders,
            ROUND(SUM(f.net_revenue), 2) AS revenue,
            MAX(f.order_date) AS last_order_date
        FROM dwh.dim_customer AS c
        LEFT JOIN dwh.fact_sales AS f ON f.customer_sk = c.customer_sk
        WHERE c.customer_sk <> 0
        GROUP BY c.customer_id, c.email, c.segment
    """,
    "channel_performance": """
        CREATE VIEW analytics.channel_performance AS
        SELECT
            ch.channel,
            COUNT(DISTINCT f.order_id) AS orders,
            ROUND(SUM(f.net_revenue), 2) AS revenue
        FROM dwh.fact_sales AS f
        JOIN dwh.dim_channel AS ch ON ch.channel_sk = f.channel_sk
        GROUP BY ch.channel
    """,
    "return_rate": """
        CREATE VIEW analytics.return_rate AS
        SELECT
            CAST(date_trunc('month', r.return_date) AS DATE) AS month,
            COUNT(*) AS returns,
            ROUND(SUM(r.refund_amount), 2) AS refund_amount
        FROM dwh.fact_returns AS r
        GROUP BY CAST(date_trunc('month', r.return_date) AS DATE)
    """,
    "web_funnel": """
        CREATE VIEW analytics.web_funnel AS
        SELECT
            et.event_type,
            COUNT(*) AS events,
            COUNT(DISTINCT f.session_id) AS sessions,
            COUNT(DISTINCT NULLIF(f.customer_sk, 0)) AS customers
        FROM dwh.fact_page_events AS f
        JOIN dwh.dim_event_type AS et ON et.event_type_sk = f.event_type_sk
        GROUP BY et.event_type
    """,
}
