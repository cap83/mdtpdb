import sqlglot

from mdtpdb.protocols.postgres.sql_frontend import handle_pg_query


class _DummyServer:
    def __init__(self) -> None:
        self.queries = 0
        self.errors = 0

    def record_query(self) -> None:
        self.queries += 1

    def record_error(self) -> None:
        self.errors += 1

    def user_must_change_password(self, user) -> bool:
        return False


class _DummyConnection:
    def __init__(self) -> None:
        self.user = "tester"
        self.server = _DummyServer()
        self._temp_tables = set()
        self.sent = None
        self.reader = object()

    def _reader(self, sql):
        return self.reader

    def send_reader(self, reader, callback) -> None:
        self.sent = (reader, callback)


def test_select_is_parsed_once_in_pg_frontend(monkeypatch):
    original = sqlglot.parse_one
    calls = []

    def counting_parse_one(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(sqlglot, "parse_one", counting_parse_one)

    connection = _DummyConnection()
    handle_pg_query(connection, "SELECT 1 -- trailing comment")

    assert connection.sent is not None
    assert len(calls) == 1


def test_select_with_union_does_not_enter_dml_parser(monkeypatch):
    original = sqlglot.parse_one
    calls = []

    def counting_parse_one(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(sqlglot, "parse_one", counting_parse_one)

    connection = _DummyConnection()
    handle_pg_query(connection, "SELECT 1 UNION ALL SELECT 2")

    assert connection.sent is not None
    assert len(calls) == 1
