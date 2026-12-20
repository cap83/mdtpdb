# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server-side clean-stage SQL for the RoastDuckStore monthly ETL."""

from __future__ import annotations

from datetime import date

FACT_COLUMNS = {
    "fact_sales": [
        "order_id",
        "line_no",
        "order_date",
        "order_ts",
        "customer_sk",
        "product_sk",
        "channel_sk",
        "quantity",
        "unit_price",
        "discount_pct",
        "net_revenue",
        "unit_cost",
        "cost_amount",
        "margin",
    ],
    "fact_returns": [
        "return_id",
        "order_id",
        "line_no",
        "return_date",
        "customer_sk",
        "product_sk",
        "reason_sk",
        "quantity",
        "refund_amount",
    ],
    "fact_page_events": [
        "event_id",
        "event_time",
        "event_date",
        "session_id",
        "customer_sk",
        "product_sk",
        "event_type_sk",
        "device_sk",
        "page_sk",
        "referrer_sk",
        "country_sk",
    ],
}

FACT_KEYS = {
    "fact_sales": ("order_id", "line_no"),
    "fact_returns": ("return_id",),
    "fact_page_events": ("event_id",),
}

FACT_DATE_COLUMNS = {
    "fact_sales": "order_date",
    "fact_returns": "return_date",
    "fact_page_events": "event_date",
}

CLEAN_TABLES = {
    name: f"staging.{name}_clean" for name in FACT_COLUMNS
}


def _date_literal(value: date) -> str:
    return value.isoformat()


def _columns_sql(columns: list[str], prefix: str = "") -> str:
    return ", ".join(f"{prefix}{column}" for column in columns)


def _merge_ctes(
    fact: str,
    source_cte: str,
    start: date,
    end: date,
    mode: str,
) -> str:
    columns = FACT_COLUMNS[fact]
    select = _columns_sql(columns)
    if mode == "merge":
        date_column = FACT_DATE_COLUMNS[fact]
        return f"""
        {source_cte},
        existing_facts AS (
            SELECT
                {select},
                0 AS _priority,
                CAST(0 AS BIGINT) AS _load_seq,
                CAST(0 AS BIGINT) AS _row_no
            FROM dwh.{fact}
            WHERE {date_column} >= DATE '{_date_literal(start)}'
              AND {date_column} < DATE '{_date_literal(end)}'
        ),
        merged AS (
            SELECT * FROM source_facts
            UNION ALL
            SELECT * FROM existing_facts
        )
        """
    return f"""
        {source_cte},
        merged AS (
            SELECT * FROM source_facts
        )
        """


def _assembly(
    fact: str,
    source_cte: str,
    start: date,
    end: date,
    mode: str,
) -> str:
    columns = FACT_COLUMNS[fact]
    keys = ", ".join(FACT_KEYS[fact])
    ctes = _merge_ctes(fact, source_cte, start, end, mode)
    return f"""
        CREATE OR REPLACE TABLE {CLEAN_TABLES[fact]} AS
        WITH {ctes}
        SELECT {_columns_sql(columns)}
        FROM merged
        QUALIFY row_number() OVER (
            PARTITION BY {keys}
            ORDER BY _priority DESC, _load_seq DESC, _row_no DESC
        ) = 1
    """


def fact_sales_sql(start: date, end: date, mode: str = "merge") -> str:
    source_cte = f"""
        source_orders AS (
            SELECT *
            FROM staging.orders
            WHERE order_date >= DATE '{_date_literal(start)}'
              AND order_date < DATE '{_date_literal(end)}'
            QUALIFY row_number() OVER (
                PARTITION BY order_id
                ORDER BY _load_seq DESC, _row_no DESC
            ) = 1
        ),
        source_items AS (
            SELECT *
            FROM staging.order_items
            QUALIFY row_number() OVER (
                PARTITION BY order_id, line_no
                ORDER BY _load_seq DESC, _row_no DESC
            ) = 1
        ),
        source_facts AS (
            SELECT
                CAST(oi.order_id AS BIGINT) AS order_id,
                CAST(oi.line_no AS INTEGER) AS line_no,
                CAST(o.order_date AS DATE) AS order_date,
                CAST(o.order_ts AS TIMESTAMP) AS order_ts,
                CAST(COALESCE(c.customer_sk, 0) AS BIGINT) AS customer_sk,
                CAST(COALESCE(p.product_sk, 0) AS BIGINT) AS product_sk,
                CAST(COALESCE(ch.channel_sk, 0) AS BIGINT) AS channel_sk,
                CAST(oi.quantity AS INTEGER) AS quantity,
                CAST(oi.unit_price AS DOUBLE) AS unit_price,
                CAST(oi.discount_pct AS DOUBLE) AS discount_pct,
                CAST(oi.line_total AS DOUBLE) AS net_revenue,
                CAST(COALESCE(p.unit_cost, 0.0) AS DOUBLE) AS unit_cost,
                CAST(ROUND(oi.quantity * COALESCE(p.unit_cost, 0.0), 2) AS DOUBLE)
                    AS cost_amount,
                CAST(ROUND(
                    oi.line_total
                    - oi.quantity * COALESCE(p.unit_cost, 0.0), 2
                ) AS DOUBLE) AS margin,
                1 AS _priority,
                CAST(oi._load_seq AS BIGINT) AS _load_seq,
                CAST(oi._row_no AS BIGINT) AS _row_no
            FROM source_items AS oi
            JOIN source_orders AS o ON o.order_id = oi.order_id
            LEFT JOIN dwh.dim_customer AS c ON c.customer_id = o.customer_id
            LEFT JOIN dwh.dim_product AS p ON p.product_id = oi.product_id
            LEFT JOIN dwh.dim_channel AS ch ON ch.channel = o.channel
            WHERE o.status = 'completed'
        )
    """
    return _assembly("fact_sales", source_cte, start, end, mode)


def fact_returns_sql(start: date, end: date, mode: str = "merge") -> str:
    source_cte = f"""
        source_orders AS (
            SELECT *
            FROM staging.orders
            WHERE order_date >= DATE '{_date_literal(start)}'
              AND order_date < DATE '{_date_literal(end)}'
            QUALIFY row_number() OVER (
                PARTITION BY order_id
                ORDER BY _load_seq DESC, _row_no DESC
            ) = 1
        ),
        order_customers AS (
            SELECT DISTINCT order_id, customer_sk
            FROM (
                SELECT
                    o.order_id,
                    COALESCE(c.customer_sk, 0) AS customer_sk
                FROM source_orders AS o
                LEFT JOIN dwh.dim_customer AS c
                    ON c.customer_id = o.customer_id
                UNION ALL
                SELECT DISTINCT order_id, customer_sk FROM dwh.fact_sales
            ) AS known_orders
        ),
        source_returns AS (
            SELECT *
            FROM staging.returns
            WHERE return_date >= DATE '{_date_literal(start)}'
              AND return_date < DATE '{_date_literal(end)}'
            QUALIFY row_number() OVER (
                PARTITION BY return_id
                ORDER BY _load_seq DESC, _row_no DESC
            ) = 1
        ),
        source_facts AS (
            SELECT
                CAST(r.return_id AS BIGINT) AS return_id,
                CAST(r.order_id AS BIGINT) AS order_id,
                CAST(r.line_no AS INTEGER) AS line_no,
                CAST(r.return_date AS DATE) AS return_date,
                CAST(COALESCE(oc.customer_sk, 0) AS BIGINT) AS customer_sk,
                CAST(COALESCE(p.product_sk, 0) AS BIGINT) AS product_sk,
                CAST(COALESCE(rr.reason_sk, 0) AS BIGINT) AS reason_sk,
                CAST(r.quantity AS INTEGER) AS quantity,
                CAST(r.refund_amount AS DOUBLE) AS refund_amount,
                1 AS _priority,
                CAST(r._load_seq AS BIGINT) AS _load_seq,
                CAST(r._row_no AS BIGINT) AS _row_no
            FROM source_returns AS r
            LEFT JOIN order_customers AS oc ON oc.order_id = r.order_id
            LEFT JOIN dwh.dim_product AS p ON p.product_id = r.product_id
            LEFT JOIN dwh.dim_return_reason AS rr ON rr.reason = r.reason
        )
    """
    return _assembly("fact_returns", source_cte, start, end, mode)


def fact_events_sql(start: date, end: date, mode: str = "merge") -> str:
    source_cte = f"""
        source_events AS (
            SELECT *
            FROM staging.page_events
            WHERE event_date >= DATE '{_date_literal(start)}'
              AND event_date < DATE '{_date_literal(end)}'
            QUALIFY row_number() OVER (
                PARTITION BY event_id
                ORDER BY _load_seq DESC, _row_no DESC
            ) = 1
        ),
        source_facts AS (
            SELECT
                CAST(e.event_id AS BIGINT) AS event_id,
                CAST(e.event_time AS TIMESTAMP) AS event_time,
                CAST(e.event_date AS DATE) AS event_date,
                CAST(e.session_id AS VARCHAR) AS session_id,
                CAST(COALESCE(c.customer_sk, 0) AS BIGINT) AS customer_sk,
                CAST(COALESCE(p.product_sk, 0) AS BIGINT) AS product_sk,
                CAST(COALESCE(et.event_type_sk, 0) AS BIGINT) AS event_type_sk,
                CAST(COALESCE(d.device_sk, 0) AS BIGINT) AS device_sk,
                CAST(COALESCE(pg.page_sk, 0) AS BIGINT) AS page_sk,
                CAST(COALESCE(rf.referrer_sk, 0) AS BIGINT) AS referrer_sk,
                CAST(COALESCE(co.country_sk, 0) AS BIGINT) AS country_sk,
                1 AS _priority,
                CAST(e._load_seq AS BIGINT) AS _load_seq,
                CAST(e._row_no AS BIGINT) AS _row_no
            FROM source_events AS e
            LEFT JOIN dwh.dim_customer AS c ON c.customer_id = e.customer_id
            LEFT JOIN dwh.dim_product AS p ON p.product_id = e.product_id
            LEFT JOIN dwh.dim_event_type AS et ON et.event_type = e.event_type
            LEFT JOIN dwh.dim_device AS d ON d.device = e.device
            LEFT JOIN dwh.dim_page AS pg ON pg.page_path = e.page_path
            LEFT JOIN dwh.dim_referrer AS rf ON rf.referrer = e.referrer
            LEFT JOIN dwh.dim_country AS co ON co.country = e.country
        )
    """
    return _assembly("fact_page_events", source_cte, start, end, mode)
