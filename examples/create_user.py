"""Create or update an MDTPDB catalog user with a password.

The script authenticates over Arrow Flight as an administrator, calls the
``create_user`` action and (by default) verifies that the new credentials can
open a session. It never writes the password to a log or SQL statement.

Examples
--------
Interactive password prompt:

    python examples/create_user.py --user alice --admin-password secret

Generate a random password and print it once:

    python examples/create_user.py --user alice --admin-password secret \
        --generate-password --superuser

Update an existing user's password:

    python examples/create_user.py --user alice --admin-password secret \
        --password 'new-strong-password' --update
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import secrets
import string
import sys
from pathlib import Path

from mdtpdb.protocols.flight_client import MdtpFlightClient


def _password(value: str | None, prompt: str) -> str:
    if value:
        return value
    value = os.environ.get("MDTPDB_NEW_PASSWORD") if "new" in prompt.lower() else None
    if value:
        return value
    first = getpass.getpass(prompt)
    second = getpass.getpass("Repeat: ")
    if first != second:
        raise SystemExit("passwords do not match")
    return first


def _generate_password(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uri", default="grpc://127.0.0.1:8815")
    parser.add_argument("--admin-user", default="admin")
    parser.add_argument(
        "--admin-password",
        help="administrator password; otherwise prompt or MDTPDB_ADMIN_PASSWORD",
    )
    parser.add_argument("--database", default="main")
    parser.add_argument("--user", required=True, help="new/updated user name")
    parser.add_argument(
        "--password",
        help="new password; omit to prompt (visible in shell history if passed)",
    )
    parser.add_argument(
        "--generate-password",
        action="store_true",
        help="generate and print a random password instead of prompting",
    )
    parser.add_argument("--superuser", action="store_true")
    parser.add_argument(
        "--update",
        action="store_true",
        help="allow replacing the password of an existing user",
    )
    parser.add_argument("--tls-ca", type=Path, help="CA PEM for grpc+tls://")
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="do not test login with the new credentials",
    )
    args = parser.parse_args()

    if args.generate_password:
        password = _generate_password()
    else:
        password = _password(args.password, "New password: ")

    if len(password) < 8:
        raise SystemExit("password must be at least 8 characters")

    admin_password = args.admin_password or os.environ.get("MDTPDB_ADMIN_PASSWORD")
    if not admin_password:
        admin_password = getpass.getpass("Administrator password: ")

    tls_root = args.tls_ca.read_bytes() if args.tls_ca else None
    client = MdtpFlightClient(args.uri, tls_root_certs=tls_root)
    client.login(
        user=args.admin_user,
        password=admin_password,
        database=args.database,
    )
    try:
        result = client.create_user(
            args.user,
            password,
            superuser=args.superuser,
            update=args.update,
        )
    finally:
        client.logout()

    print(json.dumps(result, indent=2))
    if result.get("must_change_password"):
        print("first login: password change is required")
    if args.generate_password:
        print(f"\nGenerated password for {args.user}: {password}")

    if not args.no_verify:
        probe = MdtpFlightClient(args.uri, tls_root_certs=tls_root)
        try:
            probe.login(user=args.user, password=password, database=args.database)
            print(f"login check: OK ({args.user})")
        except Exception as exc:
            print(f"login check: FAILED: {exc}", file=sys.stderr)
            return 1
        finally:
            probe.logout()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
