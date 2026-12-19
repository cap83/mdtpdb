"""Offline password recovery must work with the server stopped."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import duckdb

from mdtpdb.runtime.auth import hash_password, verify_password

ROOT = Path(__file__).resolve().parents[3]


def _catalog(tmp_path: Path) -> Path:
    path = tmp_path / "system.db"
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE catalog_user ("
        "name VARCHAR, password_hash VARCHAR, is_superuser BOOLEAN, "
        "must_change_password BOOLEAN"
        ")"
    )
    con.execute(
        "INSERT INTO catalog_user VALUES (?, ?, ?, ?)",
        ["admin", hash_password("Oldpass1!"), True, True],
    )
    con.close()
    return path


def test_reset_existing_password(tmp_path):
    catalog = _catalog(tmp_path)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "reset_password.py"),
            "--catalog",
            str(catalog),
            "--user",
            "admin",
            "--password",
            "Newpass2!",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    con = duckdb.connect(str(catalog))
    try:
        password_hash, must_change = con.execute(
            "SELECT password_hash, must_change_password "
            "FROM catalog_user WHERE name = 'admin'"
        ).fetchone()
    finally:
        con.close()

    assert verify_password("Newpass2!", password_hash)
    assert not verify_password("Oldpass1!", password_hash)
    assert must_change is False


def test_reset_rejects_unknown_user(tmp_path):
    catalog = _catalog(tmp_path)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "reset_password.py"),
            "--catalog",
            str(catalog),
            "--user",
            "nobody",
            "--password",
            "Newpass2!",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "does not exist" in result.stderr
