"""
Container smoke test: health, session login and a trivial Flight query.

    python tools/smoke_test.py [grpc://127.0.0.1:8815] [user] [password]

Works with an open server (no users) and with the admin user from
docker-compose. Used as the Docker healthcheck.
"""

import sys

from mdtpdb.protocols.flight_client import MdtpFlightClient


def main() -> int:
    uri = sys.argv[1] if len(sys.argv) > 1 else "grpc://127.0.0.1:8815"
    user = sys.argv[2] if len(sys.argv) > 2 else "admin"
    password = sys.argv[3] if len(sys.argv) > 3 else "secret"

    client = MdtpFlightClient(uri)

    health = client.health()
    if health.get("status") != "ok":
        print(f"health: unexpected status {health!r}")
        return 1

    try:
        client.login(user=user, password=password)
    except Exception:
        # A fresh catalog has no users: fall back to an anonymous session.
        client.login()

    try:
        table = client.query("select 42 as answer")
        rows = table.to_pylist()
    finally:
        client.logout()

    if rows != [{"answer": 42}]:
        print(f"query: unexpected result {rows!r}")
        return 1

    print(f"SMOKE OK: version={health.get('version')} sessions={health.get('sessions')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
