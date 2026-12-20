# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Print the main RustDuckStore sales and web-funnel analytics.

By default the monthly sections use the latest month present in
``sales.orders``. Use ``--month YYYY-MM`` to analyze a specific closed month,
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
    parser.add_argument("--database", default="rustduckstore")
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
    row = conn.execute("SELECT max(order_date) FROM sales.orders").fetchone()
    if not row or row[0] is None:
        raise SystemExit("sales.orders is empty; load a month first")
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
        print(f"RustDuckStore analytics: month={month_label}, orders range "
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
                "ROUND(SUM(oi.line_total), 2) AS revenue, "
                "SUM(oi.quantity) AS units "
                "FROM sales.order_items AS oi "
                "JOIN sales.orders AS o ON o.order_id = oi.order_id "
                "JOIN sales.products AS p ON p.product_id = oi.product_id "
                "WHERE o.status = 'completed' "
                f"AND o.order_date >= DATE '{start_sql}' "
                f"AND o.order_date < DATE '{end_sql}' "
                "GROUP BY p.category ORDER BY revenue DESC"
            ),
        )
        print_table(
            f"top {args.top} products ({month_label})",
            conn.execute(
                "SELECT p.name, p.category, "
                "ROUND(SUM(oi.line_total), 2) AS revenue, "
                "SUM(oi.quantity) AS units "
                "FROM sales.order_items AS oi "
                "JOIN sales.orders AS o ON o.order_id = oi.order_id "
                "JOIN sales.products AS p ON p.product_id = oi.product_id "
                "WHERE o.status = 'completed' "
                f"AND o.order_date >= DATE '{start_sql}' "
                f"AND o.order_date < DATE '{end_sql}' "
                "GROUP BY p.name, p.category "
                f"ORDER BY revenue DESC LIMIT {args.top}"
            ),
        )
        print_table(
            f"revenue by channel ({month_label})",
            conn.execute(
                "SELECT o.channel, COUNT(DISTINCT o.order_id) AS orders, "
                "ROUND(SUM(oi.line_total), 2) AS revenue "
                "FROM sales.orders AS o "
                "JOIN sales.order_items AS oi ON oi.order_id = o.order_id "
                "WHERE o.status = 'completed' "
                f"AND o.order_date >= DATE '{start_sql}' "
                f"AND o.order_date < DATE '{end_sql}' "
                "GROUP BY o.channel ORDER BY revenue DESC"
            ),
        )
        print_table(
            f"return rate by category ({month_label})",
            conn.execute(
                "SELECT p.category, "
                "COUNT(DISTINCT r.return_id) AS returns, "
                "COUNT(DISTINCT oi.order_id) AS ordered_orders, "
                "ROUND(100.0 * COUNT(DISTINCT r.return_id) "
                "/ NULLIF(COUNT(DISTINCT oi.order_id), 0), 2) "
                "AS return_per_100_orders "
                "FROM sales.order_items AS oi "
                "JOIN sales.products AS p ON p.product_id = oi.product_id "
                "LEFT JOIN sales.returns AS r "
                "ON r.order_id = oi.order_id AND r.line_no = oi.line_no "
                f"WHERE oi.order_id IN (SELECT order_id FROM sales.orders "
                f"WHERE order_date >= DATE '{start_sql}' "
                f"AND order_date < DATE '{end_sql}') "
                "GROUP BY p.category ORDER BY return_per_100_orders DESC"
            ),
        )
        try:
            print_table(
                f"web funnel ({month_label})",
                conn.execute(
                    "SELECT event_type, COUNT(*) AS events, "
                    "COUNT(DISTINCT session_id) AS sessions, "
                    "COUNT(DISTINCT customer_id) AS customers "
                    "FROM web.page_events "
                    f"WHERE event_date >= DATE '{start_sql}' "
                    f"AND event_date < DATE '{end_sql}' "
                    "GROUP BY event_type ORDER BY events DESC"
                ),
            )
        except psycopg.Error as exc:
            print(f"\n== web funnel ({month_label}) ==\n(skipped: {exc})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
