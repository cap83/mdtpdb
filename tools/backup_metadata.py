"""Create a metadata-only backup of the MDTPDB catalog.

The file is written by the MDTPDB parent process and is a standalone DuckDB
catalog. It contains users, roles, grants, table metadata and views, but no
parquet table data.

Example:

    python tools/backup_metadata.py \
        --uri grpc://127.0.0.1:8815 \
        --user admin --password secret \
        --path /backups/metadata-2026-12-07.duckdb

The path is interpreted on the server host/container, not on the client.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from mdtpdb.protocols.flight_client import MdtpFlightClient


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uri", default="grpc://127.0.0.1:8815")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--database", default=None)
    parser.add_argument("--path", required=True)
    parser.add_argument("--tls-ca", type=Path)
    args = parser.parse_args()

    tls_root = args.tls_ca.read_bytes() if args.tls_ca else None
    client = MdtpFlightClient(args.uri, tls_root_certs=tls_root)

    client.login(
        user=args.user,
        password=args.password,
        database=args.database,
    )
    try:
        result = client.backup_metadata(args.path)
        print(json.dumps(result, indent=2))
    finally:
        client.logout()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
