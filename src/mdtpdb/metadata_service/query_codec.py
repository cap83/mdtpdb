# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""JSON codec for query-scoped metadata subsets."""

from __future__ import annotations

from mdtpdb.catalog.enum_types import EnumTypeRef
from mdtpdb.catalog.metadata.codec import decode_entity, encode_entity
from mdtpdb.metadata_service.subset import (
    QueryDatabase,
    QueryMetadata,
    QuerySchema,
)


def _encode_table(table) -> dict:
    record = encode_entity(table)
    data = dict(record["data"])
    data["columns"] = [encode_entity(column) for column in table.columns]
    data["partitions"] = [
        encode_entity(partition) for partition in table.partitions
    ]
    return {"kind": record["kind"], "data": data}


def _decode_table(record: dict):
    data = dict(record["data"])
    columns = data.pop("columns", [])
    partitions = data.pop("partitions", [])
    table = decode_entity({"kind": record["kind"], "data": data})
    table.columns = [decode_entity(column) for column in columns]
    table.partitions = [decode_entity(partition) for partition in partitions]
    return table


def encode_query_metadata(metadata: QueryMetadata) -> dict:
    def encode_database(database) -> dict:
        return {
            "name": database.name,
            "location": database.location,
            "oid": database.oid,
            "schemas": {
                name: encode_schema(schema)
                for name, schema in database.schemas.items()
            },
        }

    def encode_schema(schema) -> dict:
        return {
            "name": schema.name,
            "oid": schema.oid,
            "tables": {
                name: _encode_table(table)
                for name, table in schema.tables.items()
            },
            "views": {
                name: encode_entity(view)
                for name, view in schema.views.items()
            },
            "functions": {
                name: encode_entity(function)
                for name, function in schema.functions.items()
            },
        }

    return {
        "databases": {
            name: encode_database(database)
            for name, database in metadata.databases.items()
        },
        "users": [encode_entity(item) for item in metadata.users],
        "roles": [encode_entity(item) for item in metadata.roles],
        "role_users": [
            encode_entity(item) for item in metadata.role_users
        ],
        "grants": [encode_entity(item) for item in metadata.grants],
        "default_privileges": [
            encode_entity(item) for item in metadata.default_privileges
        ],
        "enum_types": [
            {
                "database_name": item.database_name,
                "schema_name": item.schema_name,
                "name": item.name,
                "oid": item.oid,
                "array_oid": item.array_oid,
                "labels": list(item.labels),
            }
            for item in getattr(metadata, "enum_types", [])
        ],
    }


def decode_query_metadata(payload: dict) -> QueryMetadata:
    def decode_database(record: dict) -> QueryDatabase:
        database = QueryDatabase(
            name=record["name"],
            location=record.get("location", ""),
            oid=record.get("oid", 0),
        )
        database.schemas = {
            name: decode_schema(schema)
            for name, schema in (record.get("schemas") or {}).items()
        }
        return database

    def decode_schema(record: dict) -> QuerySchema:
        schema = QuerySchema(
            name=record["name"],
            oid=record.get("oid", 0),
        )
        schema.tables = {
            name: _decode_table(table)
            for name, table in (record.get("tables") or {}).items()
        }
        schema.views = {
            name: decode_entity(view)
            for name, view in (record.get("views") or {}).items()
        }
        schema.functions = {
            name: decode_entity(function)
            for name, function in (record.get("functions") or {}).items()
        }
        return schema

    return QueryMetadata(
        databases={
            name: decode_database(database)
            for name, database in (payload.get("databases") or {}).items()
        },
        users=[decode_entity(item) for item in payload.get("users") or []],
        roles=[decode_entity(item) for item in payload.get("roles") or []],
        role_users=[
            decode_entity(item) for item in payload.get("role_users") or []
        ],
        grants=[
            decode_entity(item) for item in payload.get("grants") or []
        ],
        default_privileges=[
            decode_entity(item)
            for item in payload.get("default_privileges") or []
        ],
        enum_types=[
            EnumTypeRef(
                database_name=item["database_name"],
                schema_name=item["schema_name"],
                name=item["name"],
                oid=int(item["oid"]),
                array_oid=int(item["array_oid"]),
                labels=tuple(item.get("labels") or []),
            )
            for item in payload.get("enum_types") or []
        ],
    )
