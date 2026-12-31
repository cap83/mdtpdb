# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

import json

from mdtpdb.sql.explain import parse_explain, render_postgres_explain


def test_parse_explain_variants():
    assert parse_explain("EXPLAIN SELECT 1").to_json_sql() == (
        "EXPLAIN (FORMAT JSON) SELECT 1"
    )
    analyze = parse_explain("EXPLAIN ANALYZE SELECT 1")
    assert analyze.analyze is True
    assert analyze.to_json_sql() == "EXPLAIN (ANALYZE, FORMAT JSON) SELECT 1"
    assert parse_explain("EXPLAIN (FORMAT JSON) SELECT 1").format == "json"
    assert (
        parse_explain("EXPLAIN (ANALYZE, FORMAT JSON) SELECT 1").analyze
        is True
    )
    assert parse_explain("SELECT 1") is None


def test_render_postgres_explain_plain_plan():
    plan = json.dumps(
        [
            {
                "name": "FILTER",
                "extra_info": {"Expression": "(i > 2)"},
                "children": [
                    {
                        "name": "RANGE",
                        "extra_info": {"Function": "RANGE"},
                        "children": [],
                    }
                ],
            }
        ]
    )
    assert render_postgres_explain(plan) == [
        "FILTER",
        "  Expression: (i > 2)",
        "  -> RANGE",
        "    Function: RANGE",
    ]


def test_render_postgres_explain_analyze_and_partition_log():
    plan = json.dumps(
        {
            "operator": [
                {
                    "type": "RESULT_COLLECTOR",
                    "children": [
                        {
                            "type": "EXPLAIN_ANALYZE",
                            "children": [
                                {
                                    "name": "FILTER",
                                    "timing": 0.01,
                                    "intermediate_rows": 2,
                                    "extra_info": {"Expression": "(i > 0)"},
                                    "children": [],
                                }
                            ],
                        }
                    ],
                }
            ],
            "planner": {"total_time": 0.002},
            "query": {"total_time": 0.02},
        }
    )
    lines = render_postgres_explain(
        plan,
        partition_log=[
            {
                "database": "main",
                "schema": "public",
                "table": "events",
                "partitions": ["p2026_01"],
                "files": ["/data/events/p2026_01/a.parquet"],
            }
        ],
    )
    assert lines == [
        "FILTER  (actual time=10.000 ms, rows=2)",
        "  Expression: (i > 0)",
        "Planning Time: 2.000 ms",
        "Execution Time: 20.000 ms",
        "Partition pruning:",
        "  main.public.events: partitions=p2026_01 files=1",
        "    /data/events/p2026_01/a.parquet",
    ]
