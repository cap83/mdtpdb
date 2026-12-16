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
    assert callable(client.logout)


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
