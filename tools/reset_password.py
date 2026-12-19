"""Reset an MDTPDB catalog password while the server is stopped.

This is the offline recovery path for the case where the only superuser has
forgotten the password. The bootstrap environment variables deliberately do
not reset an existing user, so recovery has to touch the catalog directly.

Run it only when the server/container is stopped; DuckDB does not allow a
second writer. The password is prompted for by default and never written to
the shell history or output.

Examples
--------
Source checkout:

    python tools/reset_password.py --catalog data/system.db --user admin

Docker volume:

    docker stop mdtpdb
    docker run --rm -it -v mdtpdb-data:/app/data \
        cap83/mdtpdb:latest \
        python tools/reset_password.py \
            --catalog /app/data/system.db --user admin
    docker start mdtpdb
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

import duckdb

from mdtpdb.runtime.auth import hash_password


def reset_password(catalog: Path, user: str, password: str) -> str:
    """Replace a catalog user's password and clear the first-login flag."""
    if not user:
        raise ValueError("user name is required")
    if len(password or "") < 8:
        raise ValueError("password must be at least 8 characters")
    if not catalog.is_file():
        raise ValueError(f"catalog file not found: {catalog}")

    try:
        connection = duckdb.connect(str(catalog))
    except duckdb.Error as exc:
        raise ValueError(
            "cannot open the catalog; stop the MDTPDB server/container first"
        ) from exc

    try:
        columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info('catalog_user')"
            ).fetchall()
        }
        if not columns:
            raise ValueError(f"catalog has no catalog_user table: {catalog}")

        row = connection.execute(
            "SELECT name FROM catalog_user WHERE lower(name) = lower(?)",
            [user],
        ).fetchone()
        if row is None:
            raise ValueError(f"user '{user}' does not exist")

        assignments = ["password_hash = ?"]
        values: list[object] = [hash_password(password)]
        if "must_change_password" in columns:
            assignments.append("must_change_password = false")
        connection.execute(
            "UPDATE catalog_user SET "
            + ", ".join(assignments)
            + " WHERE lower(name) = lower(?)",
            values + [user],
        )
        connection.execute("CHECKPOINT")
        return str(row[0])
    except duckdb.Error as exc:
        raise ValueError(f"cannot update the catalog: {exc}") from exc
    finally:
        connection.close()


def _password(value: str | None) -> str:
    if value:
        return value
    value = os.environ.get("MDTPDB_NEW_PASSWORD")
    if value:
        return value

    first = getpass.getpass("New password: ")
    second = getpass.getpass("Repeat: ")
    if first != second:
        raise ValueError("passwords do not match")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog",
        default="data/system.db",
        help="path to the catalog DuckDB file (default: data/system.db)",
    )
    parser.add_argument("--user", required=True, help="user to reset")
    parser.add_argument(
        "--password",
        help="new password; omit to prompt (visible in shell history if set)",
    )
    args = parser.parse_args(argv)

    try:
        password = _password(args.password)
        user = reset_password(Path(args.catalog), args.user, password)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"password reset for user '{user}'")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
