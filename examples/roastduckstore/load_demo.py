# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Create or rebuild the RoastDuckStore Kimball demo database.

The demo has a raw ``staging`` layer, Kimball dimensions/facts in ``dwh`` and
analytical views in ``analytics``.  Running the script without ``--reset``
recreates the demo schemas in the existing database; ``--reset`` drops and
recreates the whole demo database.
"""

from __future__ import annotations

import argparse
import re
from datetime import datetime
from pathlib import Path

import psycopg

from mdtpdb_client import MdtpFlightClient
from demo_schema import (
    ANALYTICS_VIEWS,
    DIMENSION_TABLES,
    FACT_TABLES,
    LOAD_RUNS_DDL,
    STAGING_TABLES,
)
from roastduckstore_data import (
    add_load_metadata,
    build_kimball_tables,
    build_tables,
)

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEMO_DATABASE = "roastduckstore"
DEMO_SCHEMAS = ("staging", "dwh", "analytics", "etl")
LEGACY_SCHEMAS = ("sales", "web")
WEB_DIMENSIONS = {
    "dim_event_type",
    "dim_device",
    "dim_page",
    "dim_referrer",
}
WEB_FACTS = {"fact_page_events"}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-host", default="127.0.0.1")
    parser.add_argument("--pg-port", type=int, default=5432)
    parser.add_argument("--pg-sslmode", default="disable")
    parser.add_argument("--flight-uri", default="grpc://127.0.0.1:8815")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--database", default=DEMO_DATABASE)
    parser.add_argument(
        "--admin-database",
        default="main",
        help="existing database used for CREATE/DROP DATABASE",
    )
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--seed", type=int, default=2025)
    parser.add_argument(
        "--with-web-events",
        action="store_true",
        help="also create the web dimensions/fact and load page events",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="drop and recreate the demo database before loading",
    )
    parser.add_argument("--tls-ca", type=Path)
    return parser.parse_args(argv)


def _identifier(value: str) -> str:
    if not IDENTIFIER_RE.fullmatch(value):
        raise SystemExit(f"invalid SQL identifier: {value!r}")
    return value


def _connect(args, database: str):
    return psycopg.connect(
        host=args.pg_host,
        port=args.pg_port,
        user=args.user,
        password=args.password,
        dbname=database,
        sslmode=args.pg_sslmode,
        autocommit=True,
        connect_timeout=10,
    )


def _create_database(args) -> None:
    database = _identifier(args.database)
    admin_database = _identifier(args.admin_database)
    if database == admin_database:
        raise SystemExit("--database and --admin-database must differ")
    with _connect(args, admin_database) as admin:
        if args.reset:
            admin.execute(f"DROP DATABASE IF EXISTS {database}")
        admin.execute(f"CREATE DATABASE IF NOT EXISTS {database}")


def _create_objects(args, with_web_events: bool) -> None:
    with _connect(args, args.database) as conn:
        for schema in (*LEGACY_SCHEMAS, *DEMO_SCHEMAS):
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        for schema in DEMO_SCHEMAS:
            conn.execute(f"CREATE SCHEMA {schema}")

        for name, ddl in STAGING_TABLES.items():
            if name == "page_events" and not with_web_events:
                continue
            conn.execute(ddl)

        for name, ddl in DIMENSION_TABLES.items():
            if name in WEB_DIMENSIONS and not with_web_events:
                continue
            conn.execute(ddl)

        for name, ddl in FACT_TABLES.items():
            if name in WEB_FACTS and not with_web_events:
                continue
            conn.execute(ddl)
            conn.execute(
                f"ALTER TABLE dwh.{name} SET PARTITION INTERVAL '1 month'"
            )

        conn.execute(LOAD_RUNS_DDL)

        for name, ddl in ANALYTICS_VIEWS.items():
            if name == "web_funnel" and not with_web_events:
                continue
            conn.execute(f"DROP VIEW IF EXISTS analytics.{name}")
            conn.execute(ddl)


def _build_payload(args):
    raw_tables = build_tables(
        scale=args.scale,
        seed=args.seed,
        with_web_events=args.with_web_events,
    )
    loaded_at = datetime.now()
    staging_tables = {}
    for (_, name), data in raw_tables.items():
        staging_tables[("staging", name)] = add_load_metadata(
            data,
            load_id=f"initial-{args.seed}",
            load_seq=1,
            loaded_at=loaded_at,
        )
    return staging_tables, build_kimball_tables(raw_tables)


def _load_tables(args, staging_tables, kimball_tables) -> None:
    tls_root = args.tls_ca.read_bytes() if args.tls_ca else None
    with MdtpFlightClient(args.flight_uri, tls_root_certs=tls_root) as client:
        health = client.health()
        print(f"server version={health['version']} sessions={health['sessions']}")
        client.login(
            user=args.user,
            password=args.password,
            database=args.database,
        )
        for (schema, table), data in staging_tables.items():
            result = client.put(
                data,
                table,
                database=args.database,
                schema=schema,
                mode="overwrite",
            )
            print(
                f"loaded {schema}.{table}: "
                f"{result.get('rows', data.num_rows)} rows"
            )
        for (schema, table), data in kimball_tables.items():
            mode = "append" if table in FACT_TABLES else "overwrite"
            result = client.put(
                data,
                table,
                database=args.database,
                schema=schema,
                mode=mode,
            )
            print(
                f"loaded {schema}.{table}: "
                f"{result.get('rows', data.num_rows)} rows"
            )


def _verify(args, staging_tables, kimball_tables) -> None:
    with _connect(args, args.database) as conn:
        for schema, table in [
            *staging_tables.keys(),
            *kimball_tables.keys(),
        ]:
            count = conn.execute(
                f"SELECT count(*) FROM {schema}.{table}"
            ).fetchone()[0]
            print(f"verified {schema}.{table}: {count} rows")
        for table in FACT_TABLES:
            if table == "fact_page_events" and not args.with_web_events:
                continue
            count = conn.execute(
                "SELECT count(*) FROM mdp.table_partitions "
                f"WHERE database_name = '{args.database}' "
                f"AND table_name = '{table}'"
            ).fetchone()[0]
            print(f"verified dwh.{table} partitions: {count}")


def main(argv=None) -> int:
    args = parse_args(argv)
    if not IDENTIFIER_RE.fullmatch(args.database):
        raise SystemExit(f"invalid database name: {args.database!r}")
    if args.scale <= 0:
        raise SystemExit("--scale must be positive")

    staging_tables, kimball_tables = _build_payload(args)
    print("RoastDuckStore demo rows:")
    for (schema, table), data in [
        *staging_tables.items(),
        *kimball_tables.items(),
    ]:
        print(f"  {schema}.{table}: {data.num_rows}")

    _create_database(args)
    _create_objects(args, args.with_web_events)
    _load_tables(args, staging_tables, kimball_tables)
    _verify(args, staging_tables, kimball_tables)
    print(
        f"\nDemo ready. Connect over PostgreSQL to database {args.database!r}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
