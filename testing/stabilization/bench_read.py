#!/usr/bin/env python3
"""Run the same read-only large-table queries against a server over PG wire."""

from __future__ import annotations

import argparse
import json
import time

import psycopg


QUERIES = {
    "full_count": "SELECT count(*) FROM public.events_facts",
    "user_filter": (
        "SELECT count(*) FROM public.events_facts "
        "WHERE user_id = 31649551"
    ),
    "date_range_count": (
        "SELECT count(*) FROM public.events_facts "
        "WHERE event_date >= DATE '2026-01-01'"
    ),
    "date_span_aggregate": (
        "SELECT count(*), sum(amount), avg(score) "
        "FROM public.events_facts "
        "WHERE event_date >= DATE '2026-01-01' "
        "AND event_date < DATE '2026-02-01'"
    ),
    "single_partition_count": (
        "SELECT count(*) FROM public.events_facts "
        "WHERE event_date = DATE '2026-01-10'"
    ),
    "limit_sample": (
        "SELECT event_id, event_date, user_id, amount "
        "FROM public.events_facts "
        "WHERE event_date >= DATE '2026-01-01' "
        "ORDER BY event_date, event_id LIMIT 1000"
    ),
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", required=True)
    parser.add_argument("--database", default="bigdata")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--label", default="server")
    parser.add_argument(
        "--queries",
        default=",".join(QUERIES),
        help="comma-separated query names",
    )
    args = parser.parse_args()

    selected = [name.strip() for name in args.queries.split(",") if name.strip()]
    unknown = [name for name in selected if name not in QUERIES]
    if unknown:
        raise SystemExit(f"unknown queries: {unknown}")

    dsn = (
        f"postgresql://{args.user}:{args.password}@"
        f"{args.host}:{args.port}/{args.database}?sslmode=disable"
    )
    runs = []
    with psycopg.connect(dsn, connect_timeout=20, autocommit=True) as conn:
        conn.execute("SET statement_timeout = 0")
        for repeat in range(args.repeats):
            for name in selected:
                sql = QUERIES[name]
                started = time.perf_counter()
                error = None
                rows = None
                try:
                    rows = conn.execute(sql).fetchall()
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                elapsed = time.perf_counter() - started
                runs.append(
                    {
                        "repeat": repeat,
                        "query": name,
                        "seconds": round(elapsed, 6),
                        "rows": rows,
                        "error": error,
                    }
                )
                print(
                    json.dumps(
                        {
                            "label": args.label,
                            **runs[-1],
                        },
                        default=str,
                        sort_keys=True,
                    ),
                    flush=True,
                )
    print(
        json.dumps(
            {
                "label": args.label,
                "summary": runs,
            },
            default=str,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
