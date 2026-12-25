"""Unit tests that do not need a running MDTPDB server."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pyarrow as pa
import pytest

from mdtpdb_client import (
    MdtpFlight_pb2 as api,
    MdtpFlightClient,
    TypedFlightApi,
)
from mdtpdb_client.typed_protocol import pack_message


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


def test_execute_handles_nanoseconds_and_union(monkeypatch):
    pytest.importorskip("pandas")
    client = MdtpFlightClient("grpc://localhost:8815")
    union = pa.UnionArray.from_sparse(
        pa.array([0, 1], type=pa.int8()),
        [
            pa.array([7, None], type=pa.int32()),
            pa.array([None, "x"], type=pa.string()),
        ],
        field_names=["i", "v"],
    )
    table = pa.table(
        {
            "u": union,
            "t": pa.array(
                [45296123456789, 45296123456789], type=pa.time64("ns")
            ),
        }
    )
    monkeypatch.setattr(client, "query", lambda sql: table)
    result = client.execute("select * from logical")
    assert result.to_dict("records") == [
        {"u": '{"i": 7}', "t": "12:34:56.123456789"},
        {"u": '{"v": "x"}', "t": "12:34:56.123456789"},
    ]


def test_typed_api_is_exposed():
    client = MdtpFlightClient("grpc://localhost:8815")
    assert isinstance(client.typed, TypedFlightApi)
    assert client.typed is client.typed
    assert callable(client.typed.get_session_resources)
    assert callable(client.typed.set_session_resources)
    assert callable(client.typed.get_server_info)
    assert callable(client.typed.create_user)


def test_typed_read_returns_arrow_table():
    client = MdtpFlightClient("grpc://localhost:8815")
    table = pa.table({"answer": [42]})
    seen = []

    class FakeFlightClient:
        def get_flight_info(self, descriptor):
            seen.append(descriptor)
            return SimpleNamespace(
                endpoints=[SimpleNamespace(ticket=object())]
            )

        def do_get(self, ticket):
            return SimpleNamespace(read_all=lambda: table)

    client.client = FakeFlightClient()
    result = client.typed.read(api.GetServerInfoRequest())

    assert result is table
    assert len(seen) == 1


def test_typed_command_unpacks_command_result():
    client = MdtpFlightClient("grpc://localhost:8815")
    result_message = api.CommandResult(message="updated", affected=1)
    actions = []

    class FakeBody:
        def to_pybytes(self):
            return pack_message(result_message)

    class FakeFlightClient:
        def do_action(self, action):
            actions.append(action)
            return iter([SimpleNamespace(body=FakeBody())])

    client.client = FakeFlightClient()
    result = client.typed.command(
        api.SetSessionResourcesRequest(threads=2)
    )

    assert result.message == "updated"
    assert result.affected == 1
    assert actions[0].type == "mdtpdb.flight.Command"


def test_typed_set_session_resources_unpacks_detail(monkeypatch):
    client = MdtpFlightClient("grpc://localhost:8815")
    detail = api.SetSessionResourcesResult(
        resources=api.SessionResources(
            memory_limit_bytes=128 * 1024**2,
            threads=2,
            resource_mode="requested",
            requested_memory_bytes=128 * 1024**2,
            requested_threads=2,
        )
    )
    result = api.CommandResult(message="updated", affected=1)
    result.detail.Pack(detail)
    requests = []

    def fake_command(request):
        requests.append(request)
        return result

    monkeypatch.setattr(client.typed, "command", fake_command)
    state = client.typed.set_session_resources(
        memory_limit_bytes=128 * 1024**2,
        threads=2,
    )

    assert state["threads"] == 2
    assert state["requested_threads"] == 2
    assert state["requested_memory_bytes"] == 128 * 1024**2
    assert requests[0].HasField("threads")
    assert requests[0].threads == 2
