# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

from mdtpdb.session.sql_session_worker import _query_relation


class _Connection:
    def __init__(self):
        self.calls = []

    def sql(self, query):
        self.calls.append(("sql", query))
        return "relation"

    def execute(self, query):
        self.calls.append(("execute", query))
        return "result"


def test_select_queries_use_relation_for_lazy_arrow_streaming():
    connection = _Connection()
    for sql in ("SELECT * FROM t", "WITH x AS (SELECT 1) SELECT * FROM x", "VALUES (1)"):
        assert _query_relation(connection, sql, sql.split()[0].lower()) == "relation"
    assert connection.calls == [
        ("sql", "SELECT * FROM t"),
        ("sql", "WITH x AS (SELECT 1) SELECT * FROM x"),
        ("sql", "VALUES (1)"),
    ]


def test_non_read_statements_keep_execute_api():
    connection = _Connection()
    assert _query_relation(connection, "INSERT INTO t VALUES (1)", "insert") == "result"
    assert connection.calls == [("execute", "INSERT INTO t VALUES (1)")]
