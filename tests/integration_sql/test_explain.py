"""PostgreSQL-style EXPLAIN and the is_duckdb_explain session option."""

from __future__ import annotations

import json
import os

import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import LiveServer

pytestmark = pytest.mark.integration


@pytest.fixture
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=4)
    try:
        server.start()
        server.connect_admin().close()
        yield server
    finally:
        server.close()


def _text_rows(cursor):
    return "\n".join(row[0] for row in cursor.fetchall())


def test_postgres_style_explain_and_duckdb_toggle(live_server):
    with live_server.connect() as conn:
        assert conn.execute(
            "SELECT mdp_get_setting('is_duckdb_explain')"
        ).fetchone()[1] == "false"

        cursor = conn.execute(
            "EXPLAIN SELECT * FROM range(3) t(i) WHERE i > 0"
        )
        assert [item.name for item in cursor.description] == ["QUERY PLAN"]
        plan = _text_rows(cursor)
        assert "FILTER" in plan
        assert "-> RANGE" in plan
        assert "Expression: (i > 0)" in plan

        cursor = conn.execute(
            "EXPLAIN ANALYZE SELECT * FROM range(3) t(i) WHERE i > 0"
        )
        assert [item.name for item in cursor.description] == ["QUERY PLAN"]
        analyze_plan = _text_rows(cursor)
        assert "actual time=" in analyze_plan
        assert "Planning Time:" in analyze_plan
        assert "Execution Time:" in analyze_plan

        cursor = conn.execute("EXPLAIN (FORMAT JSON) SELECT 1")
        assert [item.name for item in cursor.description] == ["QUERY PLAN"]
        json_plan = cursor.fetchone()[0]
        assert json.loads(json_plan)

        conn.execute("SET is_duckdb_explain = true")
        assert conn.execute(
            "SELECT mdp_get_setting('is_duckdb_explain')"
        ).fetchone()[1] == "true"
        cursor = conn.execute("EXPLAIN SELECT 1")
        assert [item.name for item in cursor.description] == [
            "explain_key",
            "explain_value",
        ]
        raw_row = cursor.fetchone()
        assert raw_row[0] in {"physical_plan", "analyzed_plan"}

        conn.execute("SET is_duckdb_explain = false")
        cursor = conn.execute("EXPLAIN SELECT 1")
        assert [item.name for item in cursor.description] == ["QUERY PLAN"]

        result = conn.execute(
            "SELECT * FROM mdp_set_setting('is_duckdb_explain', 'true')"
        ).fetchone()
        assert result[2] == "true"
        cursor = conn.execute("EXPLAIN SELECT 1")
        assert [item.name for item in cursor.description] == [
            "explain_key",
            "explain_value",
        ]


def test_pragma_explain_settings_are_applied_and_remembered(live_server):
    with live_server.connect() as conn:
        conn.execute("PRAGMA explain_output='ALL'")
        assert conn.execute(
            "SELECT mdp_get_setting('explain_output')"
        ).fetchone()[1] == "ALL"
        cursor = conn.execute("EXPLAIN SELECT 1")
        assert [item.name for item in cursor.description] == ["QUERY PLAN"]
        plan = _text_rows(cursor)
        assert "Logical Plan:" in plan
        assert "Physical Plan:" in plan

        conn.execute("PRAGMA is_duckdb_explain='true'")
        cursor = conn.execute("EXPLAIN SELECT 1")
        assert [item.name for item in cursor.description] == [
            "explain_key",
            "explain_value",
        ]
        conn.execute("PRAGMA is_duckdb_explain='false'")
        assert conn.execute(
            "SELECT mdp_get_setting('is_duckdb_explain')"
        ).fetchone()[1] == "false"
