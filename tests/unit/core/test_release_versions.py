# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server and standalone client versions must stay in lockstep."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SERVER = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
CLIENT = tomllib.loads(
    (ROOT / "packages" / "mdtpdb-client" / "pyproject.toml").read_text(
        encoding="utf-8"
    )
)


def test_server_and_client_versions_are_lockstep():
    server_version = SERVER["project"]["version"]
    client_version = CLIENT["project"]["version"]
    assert client_version == server_version
    assert f"mdtpdb-client=={server_version}" in SERVER["project"]["dependencies"]
