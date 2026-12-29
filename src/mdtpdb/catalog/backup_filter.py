# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Filter a metadata backup down to one catalog database.

The live catalog stores users and roles globally, while databases own schemas
and their objects. A single-database backup keeps the global identity tables,
the selected database subtree, grants/default privileges attached to that
subtree, and removes other database metadata. Users/roles may therefore still
contain identities that were used by other databases; that is intentional:
they are global catalog objects and do not create a second database.
"""

from __future__ import annotations

import duckdb

from mdtpdb.catalog.api.errors import CatalogError


def filter_database_backup(path, database_name: str) -> None:
    """Keep only ``database_name`` in the standalone metadata DuckDB file."""
    name = str(database_name or "").strip()
    if not name:
        raise CatalogError("backup database name is required")

    connection = duckdb.connect(str(path))
    try:
        row = connection.execute(
            "SELECT id FROM catalog_database "
            "WHERE lower(name) = lower(?)",
            [name],
        ).fetchone()
        if row is None:
            raise CatalogError(f"database '{name}' does not exist")
        database_id = int(row[0])

        connection.execute("BEGIN")
        try:
            selected_schemas = (
                "SELECT id FROM catalog_schema WHERE database_id = ?"
            )
            connection.execute(
                "DELETE FROM catalog_column WHERE table_id NOT IN "
                "(SELECT id FROM catalog_table WHERE schema_id IN "
                f"({selected_schemas}))",
                [database_id],
            )
            connection.execute(
                "DELETE FROM catalog_partition WHERE table_id NOT IN "
                "(SELECT id FROM catalog_table WHERE schema_id IN "
                f"({selected_schemas}))",
                [database_id],
            )
            connection.execute(
                "DELETE FROM catalog_table WHERE schema_id NOT IN "
                f"({selected_schemas})",
                [database_id],
            )
            connection.execute(
                "DELETE FROM catalog_view WHERE schema_id NOT IN "
                f"({selected_schemas})",
                [database_id],
            )
            connection.execute(
                "DELETE FROM catalog_function WHERE schema_id NOT IN "
                f"({selected_schemas})",
                [database_id],
            )
            connection.execute(
                "DELETE FROM catalog_schema WHERE database_id != ?",
                [database_id],
            )
            connection.execute(
                "DELETE FROM catalog_default_privilege "
                "WHERE database_oid != ("
                "SELECT oid FROM catalog_database WHERE id = ?"
                ") OR (schema_oid != 0 AND schema_oid NOT IN "
                "(SELECT oid FROM catalog_schema))",
                [database_id],
            )
            connection.execute(
                "DELETE FROM catalog_database WHERE id != ?",
                [database_id],
            )
            connection.execute(
                "DELETE FROM catalog_grant WHERE object_oid NOT IN ("
                "SELECT oid FROM catalog_database "
                "UNION SELECT oid FROM catalog_schema "
                "UNION SELECT oid FROM catalog_table "
                "UNION SELECT oid FROM catalog_view "
                "UNION SELECT oid FROM catalog_function)"
            )
            connection.execute(
                "DELETE FROM catalog_move WHERE table_id NOT IN "
                "(SELECT id FROM catalog_table)"
            )
            connection.execute("COMMIT")
        except Exception:
            connection.execute("ROLLBACK")
            raise
    except CatalogError:
        raise
    except Exception as exc:
        raise CatalogError(
            f"cannot filter metadata backup to database '{name}': {exc}"
        ) from exc
    finally:
        connection.close()
