# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Apache Superset engine spec for MDTPDB.

The engine uses the ``mdtpdb`` SQLAlchemy dialect and reuses the SQL generation
and time-grain helpers from Superset's PostgreSQL engine spec. Reflection is
provided by the MDTPDB dialect, not by PostgreSQL catalog queries.
"""

from __future__ import annotations

from superset.db_engine_specs.base import DatabaseCategory
from superset.db_engine_specs.postgres import PostgresEngineSpec


class MdtpdbEngineSpec(PostgresEngineSpec):
    """Superset engine spec for MDTPDB."""

    engine = "mdtpdb"
    engine_name = "MDTPDB"
    engine_aliases = set()

    default_driver = "psycopg2"
    drivers = {"psycopg2": "PostgreSQL wire protocol driver"}
    sqlalchemy_uri_placeholder = (
        "mdtpdb+psycopg2://user:password@host:port/dbname"
        "[?key=value&key=value...]"
    )

    metadata = {
        "description": (
            "MDTPDB is a single-node analytical database with a PostgreSQL "
            "wire frontend, Arrow Flight ingestion and parquet storage."
        ),
        "logo": (
            "https://raw.githubusercontent.com/cap83/mdtpdb/main/assets/"
            "mascot-3.1.webp"
        ),
        "homepage_url": "https://github.com/cap83/mdtpdb",
        "docs_url": "https://github.com/cap83/mdtpdb/blob/main/doc/superset.md",
        "categories": [
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.OPEN_SOURCE,
        ],
        "pypi_packages": ["mdtpdb-superset"],
        "connection_string": (
            "mdtpdb+psycopg2://{username}:{password}@{host}:{port}/{database}"
        ),
        "default_port": 5432,
        "parameters": {
            "username": "MDTPDB username",
            "password": "MDTPDB password",
            "host": "MDTPDB host, for example 127.0.0.1",
            "port": "PostgreSQL wire port (default 5432)",
            "database": "MDTPDB database name",
        },
        "connection_examples": [
            {
                "description": "Basic connection",
                "connection_string": (
                    "mdtpdb+psycopg2://{username}:{password}"
                    "@{host}:{port}/{database}"
                ),
            }
        ],
        "notes": (
            "Install mdtpdb-superset in the Superset Python environment. "
            "MDTPDB supports Arrow Flight for bulk loading; Superset is a "
            "read/query UI."
        ),
    }
