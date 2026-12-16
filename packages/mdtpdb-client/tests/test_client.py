"""Unit tests that do not need a running MDTPDB server."""

from __future__ import annotations

import sys

import pyarrow as pa
import pytest

from mdtpdb_client import MdtpFlightClient


def test_client_exposes_flight_methods():
    client = MdtpFlightClient("grpc://localhost:8815")
    assert callable(client.health)
    assert callable(client.login)
    assert callable(client.put)
    assert callable(client.query)
    assert callable(client.query_reader)
    assert callable(client.execute)
    assert callable(client.close)
    assert callable(client.logout)
    assert client.is_authenticated is False
    assert client.session_id is None
    assert client.database is None
    assert client.schema is None
    assert client.user is None


def test_context_manager_calls_logout(monkeypatch):
    client = MdtpFlightClient("grpc://localhost:8815")
    logouts: list[bool] = []
    monkeypatch.setattr(client, "logout", lambda: logouts.append(True))

    with client as entered:
        assert entered is client

    assert logouts == [True]


def test_session_properties_and_logout_reset(monkeypatch):
    client = MdtpFlightClient("grpc://localhost:8815")
    client.middleware.session_id = "session-1"
    client.middleware.session_token = "token"
    client._user = "alice"
    client._database = "demo"
    client._schema = "public"

    assert client.is_authenticated is True
    assert client.session_id == "session-1"
    assert client.user == "alice"
    assert client.database == "demo"
    assert client.schema == "public"

    class EmptyActions:
        def __iter__(self):
            return iter(())

    class FakeFlightClient:
        def do_action(self, action):
            return EmptyActions()

    client.client = FakeFlightClient()
    client.logout()

    assert client.is_authenticated is False
    assert client.session_id is None
    assert client.user is None
    assert client.database is None
    assert client.schema is None


def test_login_saves_session_state(monkeypatch):
    client = MdtpFlightClient("grpc://localhost:8815")

    class Body:
        def to_pybytes(self):
            return b'{"session_id": "s-1", "session_token": "t-1"}'

    class Result:
        body = Body()

    class FakeFlightClient:
        def do_action(self, action):
            return iter([Result()])

    client.client = FakeFlightClient()
    session_id = client.login(
        user="alice", password="secret", database="demo", schema="public"
    )

    assert session_id == "s-1"
    assert client.is_authenticated is True
    assert client.user == "alice"
    assert client.database == "demo"
    assert client.schema == "public"
    assert client.middleware.session_token == "t-1"


def test_put_rejects_unknown_compression():
    client = MdtpFlightClient("grpc://localhost:8815")
    with pytest.raises(ValueError, match="lz4.*zstd"):
        client.put(
            pa.table({"id": [1]}),
            "events",
            compression="snappy",  # type: ignore[arg-type]
        )


def test_execute_requires_pandas(monkeypatch):
    client = MdtpFlightClient("grpc://localhost:8815")
    monkeypatch.setitem(sys.modules, "pandas", None)
    with pytest.raises(ImportError, match="mdtpdb-client\\[pandas\\]"):
        client.execute("select 1")


def test_execute_can_use_pandas(monkeypatch):
    pytest.importorskip("pandas")
    client = MdtpFlightClient("grpc://localhost:8815")
    monkeypatch.setattr(
        client,
        "query",
        lambda sql: pa.table({"answer": [42]}),
    )
    result = client.execute("select 42 as answer")
    assert result.to_dict("records") == [{"answer": 42}]
