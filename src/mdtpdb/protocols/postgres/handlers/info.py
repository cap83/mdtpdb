# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL info, pg_database and raw-query helpers/handlers."""

from __future__ import annotations

import re

import duckdb
import pyarrow as pa
import sqlglot
from sqlglot import exp

from mdtpdb import __version__
from mdtpdb.runtime.logger import log
from mdtpdb.protocols.postgres.text import first_line, split_sqlstate, strip_sql_comments
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.rewrite import RewriteError

_INFO_CALL = re.compile(
    r"^\s*select\s+(?P<name>mdp_(?:version|session_id|current_user|"
    r"current_database|current_schema|uptime_seconds|catalog_version|"
    r"refresh_metadata|is_superuser)|pg_backend_pid)\s*\(\s*\)\s*"
    r"(?:as\s+(?P<alias>[a-z_][a-z0-9_$]*))?\s*;?\s*$",
    re.IGNORECASE,
)

_PG_DATABASE_SCHEMA = pa.schema(
    [
        ("oid", pa.int64()),
        ("datname", pa.string()),
        ("datdba", pa.int64()),
        ("encoding", pa.int64()),
        ("datcollate", pa.string()),
        ("datctype", pa.string()),
        ("datistemplate", pa.bool_()),
        ("datallowconn", pa.bool_()),
        ("datconnlimit", pa.int64()),
        ("datlastsysoid", pa.int64()),
        ("datfrozenxid", pa.int64()),
        ("datminmxid", pa.int64()),
        ("dattablespace", pa.int64()),
        ("datacl", pa.string()),
    ]
)

def _info_call(sql: str):
    match = _INFO_CALL.match(strip_sql_comments(sql))
    if match is None:
        return None
    return match.group("name").lower(), match.group("alias")

def _pg_database_only_query(sql: str) -> bool:
    """True for a SELECT whose only relation is pg_database.

    This is the query DBeaver uses when "Show all databases" is enabled.
    Serving it from the live snapshot avoids both unqualified pg_catalog
    resolution and riffq's cached catalog context.
    """
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception:
        return False
    if not isinstance(expression, exp.Select):
        return False
    tables = list(expression.find_all(exp.Table))
    if len(tables) != 1:
        return False
    table = tables[0]
    db = table.args.get("db")
    schema = (db.name if db is not None else "").lower()
    return (
        table.name.lower() == "pg_database"
        and schema in ("", "pg_catalog")
    )

def _pg_database_table(metadata) -> pa.Table:
    rows = []
    for database in (metadata.databases.values() if metadata else []):
        rows.append(
            {
                "oid": int(database.oid),
                "datname": database.name,
                "datdba": int(database.owner_oid or 0),
                "encoding": 6,
                "datcollate": "C",
                "datctype": "C",
                "datistemplate": False,
                "datallowconn": True,
                "datconnlimit": -1,
                "datlastsysoid": 0,
                "datfrozenxid": 0,
                "datminmxid": 0,
                "dattablespace": 1663,
                "datacl": None,
            }
        )
    return pa.Table.from_pylist(rows, schema=_PG_DATABASE_SCHEMA)


class InfoCommandMixin:
    """Connection mixin for mdtp info functions, pg_database and mdp_query."""

    def _handle_info_call(self, info_call, callback) -> None:
        try:
            table = self._info_table(*info_call)
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = split_sqlstate(first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        self.send_reader(self._arrow_reader(table), callback)

    def _info_value(self, name: str):
        if name == "mdp_version":
            return __version__
        if name in ("mdp_session_id", "pg_backend_pid"):
            with self._lock:
                self._login()
                return self._session_id
        if name == "mdp_current_user":
            return self.user or ""
        if name == "mdp_current_database":
            return self.database or self.server.config.default_db_name
        if name == "mdp_current_schema":
            return "public"
        if name == "mdp_uptime_seconds":
            return float(self.server.health()["uptime_seconds"])
        if name == "mdp_catalog_version":
            return int(self.server.metadata_store.version)
        if name == "mdp_refresh_metadata":
            if not self.server.is_superuser(self.user):
                raise RewriteError(
                    "permission denied to refresh metadata",
                    "42501",
                )
            self.server.refresh_metadata()
            return int(self.server.metadata_store.version)
        if name == "mdp_is_superuser":
            return bool(self.server.is_superuser(self.user))
        raise ValueError(f"unknown mdtpdb info function: {name}")

    def _info_table(self, name: str, alias: str | None = None):
        value = self._info_value(name)
        return pa.table({(alias or name): [value]})

    def _handle_pg_database(self, sql: str, callback) -> None:
        metadata = self.server.snapshot()
        table = _pg_database_table(metadata)
        connection = duckdb.connect(":memory:")
        try:
            connection.register("pg_database", table)
            # DuckDB does not allow user objects in its internal pg_catalog
            # schema; the only relation in this diagnostic query is the
            # catalog table, so dropping the qualifier is equivalent.
            query = re.sub(r"\bpg_catalog\.", "", sql, flags=re.IGNORECASE)
            result = connection.execute(query).to_arrow_table()
        finally:
            connection.close()
        self.send_reader(self._arrow_reader(result), callback)

    def _handle_raw_query(self, sql: str, callback) -> None:
        """Execute SQL in the session, bypassing the DataFusion parser."""
        if not sql.strip():
            self.server.record_error()
            callback(("ERROR", "42601", "mdp_query: SQL is empty"), is_error=True)
            return

        try:
            reader = self._reader(sql)
        except Exception as exc:
            log.info("pg: mdp_query failed: %s", exc)
            self.server.record_error()
            code, message = split_sqlstate(first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        self.send_reader(reader, callback)
