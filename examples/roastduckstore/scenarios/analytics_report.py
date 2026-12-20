# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Print the main RoastDuckStore Kimball sales and web-funnel analytics.

By default the monthly sections use the latest month present in
``dwh.fact_sales``. Use ``--month YYYY-MM`` to analyze a specific closed month,
for example after loading a new month from CSV.
"""

from __future__ import annotations

import argparse
from datetime import date

import psycopg

from load_month import month_bounds


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", help="YYYY-MM; default: latest sales month")
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--pg-host", default="127.0.0.1")
    parser.add_argument("--pg-port", type=int, default=5432)
    parser.add_argument("--pg-sslmode", default="disable")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--database", default="roastduckstore")
    return parser.parse_args(argv)


def print_table(title: str, cursor) -> None:
    columns = [column.name for column in cursor.description]
    rows = cursor.fetchall()
    print(f"\n== {title} ==")
    if not rows:
        print("(no rows)")
        return
    widths = [max(len(str(column)), *(len(str(row[i])) for row in rows))
              for i, column in enumerate(columns)]
    print("  ".join(str(column).ljust(widths[i]) for i, column in enumerate(columns)))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print("  ".join(str(value).ljust(widths[i])
                        for i, value in enumerate(row)))


def month_range(conn, month: str | None) -> tuple[date, date, str]:
    if month:
        start, end = month_bounds(month)
        return start, end, month
    row = conn.execute("SELECT max(order_date) FROM dwh.fact_sales").fetchone()
    if not row or row[0] is None:
        raise SystemExit("dwh.fact_sales is empty; load a month first")
    latest = row[0]
    if isinstance(latest, str):
        latest = date.fromisoformat(latest)
    start = date(latest.year, latest.month, 1)
    end = date(latest.year + (latest.month == 12),
               1 if latest.month == 12 else latest.month + 1, 1)
    return start, end, f"{start.year:04d}-{start.month:02d}"


def main(argv=None) -> int:
    args = parse_args(argv)
    with psycopg.connect(
        host=args.pg_host,
        port=args.pg_port,
        user=args.user,
        password=args.password,
        dbname=args.database,
        sslmode=args.pg_sslmode,
        autocommit=True,
        connect_timeout=10,
    ) as conn:
        start, end, month_label = month_range(conn, args.month)
        start_sql = start.isoformat()
        end_sql = end.isoformat()
        print(f"RoastDuckStore analytics: month={month_label}, date range "
              f"{start_sql}..{end_sql}")

        print_table(
            "monthly completed revenue (last 12 months)",
            conn.execute(
                "SELECT * FROM analytics.monthly_revenue "
                "ORDER BY month DESC LIMIT 12"
            ),
        )
        print_table(
            f"revenue by category ({month_label})",
            conn.execute(
                "SELECT p.category, "
                "ROUND(SUM(f.net_revenue), 2) AS revenue, "
                "SUM(f.quantity) AS units "
                "FROM dwh.fact_sales AS f "
                "JOIN dwh.dim_product AS p ON p.product_sk = f.product_sk "
                f"WHERE f.order_date >= DATE '{start_sql}' "
                f"AND f.order_date < DATE '{end_sql}' "
                "GROUP BY p.category ORDER BY revenue DESC"
            ),
        )
        print_table(
            f"top {args.top} products ({month_label})",
            conn.execute(
                "SELECT p.name, p.category, "
                "ROUND(SUM(f.net_revenue), 2) AS revenue, "
                "SUM(f.quantity) AS units "
                "FROM dwh.fact_sales AS f "
                "JOIN dwh.dim_product AS p ON p.product_sk = f.product_sk "
                f"WHERE f.order_date >= DATE '{start_sql}' "
                f"AND f.order_date < DATE '{end_sql}' "
                "GROUP BY p.name, p.category "
                f"ORDER BY revenue DESC LIMIT {args.top}"
            ),
        )
        print_table(
            f"revenue by channel ({month_label})",
            conn.execute(
                "SELECT ch.channel, COUNT(DISTINCT f.order_id) AS orders, "
                "ROUND(SUM(f.net_revenue), 2) AS revenue "
                "FROM dwh.fact_sales AS f "
                "JOIN dwh.dim_channel AS ch ON ch.channel_sk = f.channel_sk "
                f"WHERE f.order_date >= DATE '{start_sql}' "
                f"AND f.order_date < DATE '{end_sql}' "
                "GROUP BY ch.channel ORDER BY revenue DESC"
            ),
        )
        print_table(
            f"returns by category ({month_label})",
            conn.execute(
                "SELECT p.category, "
                "COUNT(DISTINCT r.return_id) AS returns, "
                "ROUND(SUM(r.refund_amount), 2) AS refund_amount "
                "FROM dwh.fact_returns AS r "
                "JOIN dwh.dim_product AS p ON p.product_sk = r.product_sk "
                f"WHERE r.return_date >= DATE '{start_sql}' "
                f"AND r.return_date < DATE '{end_sql}' "
                "GROUP BY p.category ORDER BY refund_amount DESC"
            ),
        )
        try:
            print_table(
                f"web funnel ({month_label})",
                conn.execute(
                    "SELECT et.event_type, COUNT(*) AS events, "
                    "COUNT(DISTINCT f.session_id) AS sessions, "
                    "COUNT(DISTINCT NULLIF(f.customer_sk, 0)) AS customers "
                    "FROM dwh.fact_page_events AS f "
                    "JOIN dwh.dim_event_type AS et "
                    "ON et.event_type_sk = f.event_type_sk "
                    f"WHERE f.event_date >= DATE '{start_sql}' "
                    f"AND f.event_date < DATE '{end_sql}' "
                    "GROUP BY et.event_type ORDER BY events DESC"
                ),
            )
        except psycopg.Error as exc:
            print(f"\n== web funnel ({month_label}) ==\n(skipped: {exc})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
