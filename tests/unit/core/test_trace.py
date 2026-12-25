# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

import json
import logging
import time

from mdtpdb.runtime.trace import start_trace, trace_enabled


def test_trace_disabled_by_default(monkeypatch):
    monkeypatch.delenv("MDTPDB_TRACE", raising=False)
    assert not trace_enabled()
    assert start_trace("select", protocol="pg") is None


def test_trace_records_stages_as_json(monkeypatch, caplog):
    monkeypatch.setenv("MDTPDB_TRACE", "1")
    trace = start_trace(
        "select",
        protocol="flight",
        sql="SELECT 1",
        user="admin",
        database="main",
    )
    assert trace is not None
    trace.add("metadata", 0.001)
    with trace.stage("parse"):
        time.sleep(0.001)
    with trace.stage("rewrite"):
        pass
    trace.add("execute", 0.002)
    trace.add("result_return", 0.003)
    with caplog.at_level(logging.INFO, logger="mdtpdb"):
        trace.finish(rows=1, batches=1)

    lines = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("mdp_trace ")
    ]
    assert len(lines) == 1
    payload = json.loads(lines[0].removeprefix("mdp_trace "))
    assert payload["kind"] == "select"
    assert payload["protocol"] == "flight"
    assert payload["sql"] == "SELECT 1"
    assert payload["rows"] == 1
    assert payload["batches"] == 1
    assert set(payload["stages"]) >= {
        "metadata",
        "parse",
        "rewrite",
        "execute",
        "result_return",
    }
    assert payload["stages"]["parse"] >= 0.0
    assert payload["total_seconds"] >= 0.0
