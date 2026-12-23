# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Row builders for the storage and ACL system views."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa

from mdtpdb.catalog.metadata.model import (
    DatabaseMetadata,
    DefaultPrivilegeMetadata,
    GrantMetadata,
    Metadata,
    RoleMetadata,
    SchemaMetadata,
    TableMetadata,
    UserMetadata,
    ViewMetadata,
)
from mdtpdb.storage.files.s3 import is_s3_uri


def human_bytes(value: int | None) -> str | None:
    if value is None:
        return None
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if size < 1024 or unit == "PiB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return None


def _table_location(database: DatabaseMetadata, schema: SchemaMetadata, table: TableMetadata) -> str:
    if table.location:
        return str(table.location)
    return str(Path(database.location) / schema.name / table.name)


def _local_files(location: str) -> tuple[int, int, datetime | None]:
    folder = Path(location)
    if not folder.exists():
        return 0, 0, None
    files = [path for path in folder.rglob("*.parquet") if path.is_file()]
    size = sum(path.stat().st_size for path in files)
    modified = max((path.stat().st_mtime for path in files), default=None)
    stamp = (
        datetime.fromtimestamp(modified, timezone.utc) if modified is not None else None
    )
    return len(files), size, stamp


def storage_rows(metadata: Metadata, snapshot_version: int = 0):
    """Return per-table and per-database size rows."""
    tables = []
    databases = []

    for database in metadata.databases.values():
        database_rows = []
        for schema in database.schemas.values():
            for table in schema.tables.values():
                location = _table_location(database, schema, table)
                external = is_s3_uri(location)
                files, size, modified = (0, None, None) if external else _local_files(location)
                database_rows.append((external, size, files))
                tables.append(
                    {
                        "database_name": database.name,
                        "schema_name": schema.name,
                        "table_name": table.name,
                        "object_type": "table",
                        "external": external,
                        "size_bytes": size,
                        "size_human": human_bytes(size),
                        "file_count": None if external else files,
                        "last_modified": modified,
                        "location": location,
                    }
                )

        managed = sum(size for external, size, _ in database_rows if not external and size is not None)
        files = sum(files for external, _, files in database_rows if not external)
        external_count = sum(1 for external, _, _ in database_rows if external)
        databases.append(
            {
                "database_name": database.name,
                "location": str(database.location),
                "size_bytes": managed,
                "size_human": human_bytes(managed),
                "managed_bytes": managed,
                "external_bytes": None if external_count else 0,
                "table_count": len(database_rows),
                "file_count": files,
                "snapshot_version": int(snapshot_version),
            }
        )

    return databases, tables


def _subject_name(subject_oid: int, users, roles) -> tuple[str, str]:
    for user in users:
        if user.oid == subject_oid:
            return user.name, "user"
    for role in roles:
        if role.oid == subject_oid:
            return role.name, "role"
    return str(subject_oid), "unknown"


def _object_index(metadata: Metadata):
    index = {}
    for database in metadata.databases.values():
        index[database.oid] = {
            "object_type": "database",
            "database_name": database.name,
            "schema_name": None,
            "object_name": database.name,
            "owner_oid": database.owner_oid,
        }
        for schema in database.schemas.values():
            index[schema.oid] = {
                "object_type": "schema",
                "database_name": database.name,
                "schema_name": schema.name,
                "object_name": schema.name,
                "owner_oid": schema.owner_oid,
            }
            for table in schema.tables.values():
                index[table.oid] = {
                    "object_type": "table",
                    "database_name": database.name,
                    "schema_name": schema.name,
                    "object_name": table.name,
                    "owner_oid": table.owner_oid,
                }
            for view in schema.views.values():
                index[view.oid] = {
                    "object_type": "view",
                    "database_name": database.name,
                    "schema_name": schema.name,
                    "object_name": view.name,
                    "owner_oid": view.owner_oid,
                }
    return index


def _owner_name(owner_oid: int, users) -> str | None:
    for user in users:
        if user.oid == owner_oid:
            return user.name
    return None


def privilege_rows(metadata: Metadata) -> list[dict]:
    object_index = _object_index(metadata)
    index_by_type = {}
    for oid, obj in object_index.items():
        index_by_type.setdefault(obj["object_type"], {})[oid] = obj

    rows = []
    for grant in metadata.grants:
        obj = index_by_type.get(grant.object_kind, {}).get(grant.object_oid)
        if obj is None:
            continue
        grantee, grantee_type = _subject_name(grant.subject_oid, metadata.users, metadata.roles)
        rows.append(
            {
                "grantee": grantee,
                "grantee_type": grantee_type,
                "grantor": _owner_name(obj["owner_oid"], metadata.users),
                "privilege": grant.privilege.upper(),
                "object_type": obj["object_type"],
                "database_name": obj["database_name"],
                "schema_name": obj["schema_name"],
                "object_name": obj["object_name"],
                "object_owner": _owner_name(obj["owner_oid"], metadata.users),
                "grantable": bool(grant.grantable),
            }
        )
    return rows


ROLES_SCHEMA = pa.schema(
    [
        ("role_name", pa.string()),
        ("member_name", pa.string()),
    ]
)


def role_rows(metadata: Metadata) -> list[dict]:
    rows = []
    for role in metadata.roles:
        members = [
            user
            for user in metadata.users
            if any(
                m.role_id == role.id and m.user_id == user.id
                for m in metadata.role_users
            )
        ]
        if not members:
            rows.append({"role_name": role.name, "member_name": None})
        for member in members:
            rows.append(
                {"role_name": role.name, "member_name": member.name}
            )
    return rows


def user_rows(metadata: Metadata) -> list[dict]:
    return [
        {
            "name": user.name,
            "oid": int(user.oid),
            "superuser": bool(user.is_superuser),
            "must_change_password": bool(user.must_change_password),
            "password_set": bool(user.password_hash),
        }
        for user in metadata.users
    ]


def default_privilege_rows(metadata: Metadata) -> list[dict]:
    database_by_oid = {db.oid: db for db in metadata.databases.values()}
    schema_by_oid = {}
    for database in metadata.databases.values():
        for schema in database.schemas.values():
            schema_by_oid[schema.oid] = (database, schema)

    rows = []
    for default in metadata.default_privileges:
        database = database_by_oid.get(default.database_oid)
        schema = schema_by_oid.get(default.schema_oid, (None, None))[1]
        database_name = database.name if database else None
        schema_name = schema.name if schema else ("*" if default.schema_oid == 0 else None)
        grantee, grantee_type = _subject_name(default.subject_oid, metadata.users, metadata.roles)
        rows.append(
            {
                "owner_name": _owner_name(default.owner_oid, metadata.users),
                "object_type": default.object_kind,
                "database_name": database_name,
                "schema_name": schema_name,
                "grantee": grantee,
                "grantee_type": grantee_type,
                "privilege": default.privilege.upper(),
                "grantable": bool(default.grantable),
            }
        )
    return rows

def partition_rows(metadata: Metadata) -> list[dict]:
    """Rows for mdp.table_partitions (catalog-managed partitions)."""
    rows = []
    for database in metadata.databases.values():
        for schema in database.schemas.values():
            for table in schema.tables.values():
                if not getattr(table, "partition_strategy", None):
                    continue
                for partition in getattr(table, "partitions", []) or []:
                    rows.append(
                        {
                            "database_name": database.name,
                            "schema_name": schema.name,
                            "table_name": table.name,
                            "partition_name": partition.name,
                            "strategy": table.partition_strategy,
                            "column_name": table.partition_column,
                            "lower_bound": partition.lower,
                            "upper_bound": partition.upper,
                            "list_values": ", ".join(partition.values or []),
                            "directory": partition.directory,
                            "file_count": len(partition.files or []),
                            "rows": int(partition.rows or 0),
                            "file_bytes": int(partition.file_bytes or 0),
                            "state": partition.state,
                            "partition_interval": getattr(
                                table, "partition_interval", None
                            ),
                            "partition_retention": getattr(
                                table, "partition_retention", None
                            ),
                        }
                    )
    return rows
