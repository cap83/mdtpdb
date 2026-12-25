# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Typed, process-neutral representation of a catalog metadata snapshot.

The catalog write model uses Python dataclasses linked through a class-level
catalog. A metadata service must not receive a reference to that mutable
structure. This module converts the flat entity data into a plain dictionary
and rebuilds an independent snapshot tree on the receiving side.

Only fields that are persisted in the catalog database are transferred.
Navigation-only fields (database schemas, schema tables/views/functions,
table columns/partitions) are rebuilt from the owning entity relationships.
"""

from __future__ import annotations

import copy
from contextlib import contextmanager
from dataclasses import fields
from typing import Any

from .model import (
    ColumnMetadata,
    DatabaseMetadata,
    DefaultPrivilegeMetadata,
    EnumTypeMetadata,
    FunctionMetadata,
    GrantMetadata,
    Metadata,
    MetadataEntity,
    MetadataObject,
    PartitionMetadata,
    RoleMetadata,
    RoleUserMetadata,
    SchemaMetadata,
    TableMetadata,
    UserMetadata,
    ViewMetadata,
)

SNAPSHOT_FORMAT = 1

_ENTITY_TYPES = {cls.__name__: cls for cls in MetadataEntity.all()}


def _encode_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [_encode_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _encode_value(item) for key, item in value.items()}
    raise TypeError(f"unsupported metadata value type: {type(value).__name__}")


def encode_entity(obj: MetadataEntity) -> dict[str, Any]:
    """Encode one catalog entity using only persisted field values."""
    if not isinstance(obj, MetadataEntity):
        raise TypeError("metadata entity expected")
    data: dict[str, Any] = {}
    for field in fields(type(obj)):
        if field.metadata.get("storage", True) is False:
            continue
        data[field.name] = _encode_value(getattr(obj, field.name))
    return {"kind": type(obj).__name__, "data": data}


@contextmanager
def _without_catalog_registration(metadata_catalog):
    """Construct entities without registering them in the source catalog."""
    previous = MetadataObject.catalog
    MetadataObject.catalog = metadata_catalog
    try:
        yield
    finally:
        MetadataObject.catalog = previous


def _decode_entity_record(record: dict[str, Any]) -> MetadataEntity:
    if not isinstance(record, dict):
        raise TypeError("encoded entity must be an object")
    kind = record.get("kind")
    data = record.get("data")
    cls = _ENTITY_TYPES.get(kind)
    if cls is None:
        raise ValueError(f"unknown metadata entity kind: {kind!r}")
    if not isinstance(data, dict):
        raise TypeError(f"entity {kind!r} data must be an object")
    try:
        return cls(**data)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid metadata entity {kind!r}: {exc}") from exc


def decode_entities(
    records: list[dict[str, Any]],
    *,
    register: bool = False,
) -> list[MetadataEntity]:
    """Decode flat entity records.

    By default objects are not registered in the global catalog. This is used
    by the metadata read model, which owns its snapshot tree independently of
    the catalog writer process.
    """
    if not isinstance(records, list):
        raise TypeError("metadata entities must be a list")
    with _without_catalog_registration(
        MetadataObject.catalog if register else None
    ):
        return [_decode_entity_record(record) for record in records]


def decode_entity(
    record: dict[str, Any],
    *,
    register: bool = False,
) -> MetadataEntity:
    return decode_entities([record], register=register)[0]


def iter_metadata_entities(metadata: Metadata) -> list[MetadataEntity]:
    """Collect the complete flat entity set from a resolved metadata tree."""
    entities: list[MetadataEntity] = []
    seen: set[int] = set()

    def add(obj: MetadataEntity) -> None:
        object_id = id(obj)
        if object_id in seen:
            return
        seen.add(object_id)
        entities.append(obj)

    for db in metadata.databases.values():
        add(db)
        for schema in db.schemas.values():
            add(schema)
            for table in schema.tables.values():
                add(table)
                for column in table.columns:
                    add(column)
                for partition in table.partitions:
                    add(partition)
            for view in schema.views.values():
                add(view)
            for function in schema.functions.values():
                add(function)
            for enum_type in schema.enum_types.values():
                add(enum_type)

    for items in (
        metadata.users,
        metadata.roles,
        metadata.role_users,
        metadata.grants,
        metadata.default_privileges,
    ):
        for obj in items or []:
            add(obj)

    return entities


def encode_metadata(metadata: Metadata) -> dict[str, Any]:
    """Serialize a resolved catalog snapshot without object references."""
    return {
        "format": SNAPSHOT_FORMAT,
        "name": metadata.name,
        "version": metadata.version,
        "entities": [encode_entity(obj) for obj in iter_metadata_entities(metadata)],
    }


def encode_change_set(changed, deleted) -> dict[str, Any]:
    """Serialize changed and deleted catalog entities for the change log."""
    changed_entities: list[dict[str, Any]] = []
    for cls in sorted(changed, key=lambda item: item.__name__):
        for obj in changed.get(cls, ()):
            changed_entities.append(encode_entity(obj))

    deleted_entities: list[dict[str, Any]] = []
    for cls in sorted(deleted, key=lambda item: item.__name__):
        for obj_id in deleted.get(cls, ()):
            deleted_entities.append(
                {"kind": cls.__name__, "id": int(obj_id)}
            )
    return {
        "format": SNAPSHOT_FORMAT,
        "entities": changed_entities,
        "deleted": deleted_entities,
    }


def decode_change_set(payload: dict[str, Any]) -> dict[str, Any]:
    """Decode a change-set payload into independent entity objects.

    Deletions are returned as ``{kind, id}`` records; the caller applies the
    records to its own read-model store.
    """
    if not isinstance(payload, dict):
        raise TypeError("metadata change set must be an object")
    if payload.get("format") != SNAPSHOT_FORMAT:
        raise ValueError(
            f"unsupported metadata change-set format: {payload.get('format')!r}"
        )
    deleted = payload.get("deleted") or []
    if not isinstance(deleted, list):
        raise TypeError("metadata change-set deletions must be a list")
    deleted_records: list[dict[str, Any]] = []
    for record in deleted:
        if not isinstance(record, dict):
            raise TypeError("encoded deletion must be an object")
        kind = record.get("kind")
        if kind not in _ENTITY_TYPES:
            raise ValueError(f"unknown metadata entity kind: {kind!r}")
        deleted_records.append({"kind": kind, "id": int(record["id"])})
    return {
        "entities": decode_entities(payload.get("entities") or []),
        "deleted": deleted_records,
    }


def _entities_by_type(
    entities: list[MetadataEntity],
) -> dict[type, list[MetadataEntity]]:
    result: dict[type, list[MetadataEntity]] = {}
    for obj in entities:
        result.setdefault(type(obj), []).append(obj)
    return result


def _by_id(entities: list[MetadataEntity]) -> dict[int, MetadataEntity]:
    return {obj.id: obj for obj in entities}


def _tree_copy(entity):
    """Copy an entity while clearing navigation fields mutated by the tree.

    The read-model store keeps flat entities and rebuilds the nested tree
    after every change set. Reusing the same TableMetadata object would append
    its columns again on each rebuild, producing duplicate pg_attribute rows.
    """
    clone = copy.copy(entity)
    if isinstance(clone, DatabaseMetadata):
        clone.schemas = {}
    elif isinstance(clone, SchemaMetadata):
        clone.tables = {}
        clone.views = {}
        clone.functions = {}
        clone.enum_types = {}
    elif isinstance(clone, TableMetadata):
        clone.columns = []
        clone.partitions = []
    return clone


def decode_metadata(payload: dict[str, Any]) -> Metadata:
    """Build an independent Metadata tree from an encoded snapshot.

    The decoded objects are not registered in the global catalog. The caller
    owns the resulting tree and can atomically replace its previous snapshot.
    """
    if not isinstance(payload, dict):
        raise TypeError("metadata snapshot must be an object")
    if payload.get("format") != SNAPSHOT_FORMAT:
        raise ValueError(
            f"unsupported metadata snapshot format: {payload.get('format')!r}"
        )
    entities = decode_entities(payload.get("entities") or [])
    return build_metadata(
        entities,
        name=str(payload.get("name") or ""),
        version=str(payload.get("version") or "1.0"),
    )


def build_metadata(
    entities: list[MetadataEntity],
    *,
    name: str = "",
    version: str = "1.0",
) -> Metadata:
    """Build an independent Metadata tree from already-decoded entities."""
    grouped = _entities_by_type(entities)

    metadata = Metadata()
    metadata.name = name
    metadata.version = version

    databases = {
        obj.id: _tree_copy(obj)
        for obj in grouped.get(DatabaseMetadata, [])
    }
    schemas = {
        obj.id: _tree_copy(obj)
        for obj in grouped.get(SchemaMetadata, [])
    }
    tables = {
        obj.id: _tree_copy(obj)
        for obj in grouped.get(TableMetadata, [])
    }
    columns = _by_id(grouped.get(ColumnMetadata, []))
    partitions = _by_id(grouped.get(PartitionMetadata, []))
    views = _by_id(grouped.get(ViewMetadata, []))
    functions = _by_id(grouped.get(FunctionMetadata, []))
    enum_types = {
        obj.id: _tree_copy(obj)
        for obj in grouped.get(EnumTypeMetadata, [])
    }

    for database in databases.values():
        metadata.add_database(database)
    for schema in schemas.values():
        database = databases.get(schema.database_id)
        if database is not None:
            database.add_schema(schema)
    for table in tables.values():
        schema = schemas.get(table.schema_id)
        if schema is not None:
            schema.add_table(table)
    for column in columns.values():
        table = tables.get(column.table_id)
        if table is not None:
            table.add_column(column)
    for partition in partitions.values():
        table = tables.get(partition.table_id)
        if table is not None:
            table.add_partition(partition)
    for view in views.values():
        schema = schemas.get(view.schema_id)
        if schema is not None:
            schema.add_view(view)
    for function in functions.values():
        schema = schemas.get(function.schema_id)
        if schema is not None:
            schema.add_function(function)
    for enum_type in enum_types.values():
        schema = schemas.get(enum_type.schema_id)
        if schema is not None:
            schema.add_enum_type(enum_type)

    metadata.enum_types = list(enum_types.values())
    metadata.users = list(grouped.get(UserMetadata, []))
    metadata.roles = list(grouped.get(RoleMetadata, []))
    metadata.role_users = list(grouped.get(RoleUserMetadata, []))
    metadata.grants = list(grouped.get(GrantMetadata, []))
    metadata.default_privileges = list(
        grouped.get(DefaultPrivilegeMetadata, [])
    )
    return metadata



__all__ = [
    "SNAPSHOT_FORMAT",
    "build_metadata",
    "decode_change_set",
    "decode_entities",
    "decode_entity",
    "decode_metadata",
    "encode_change_set",
    "encode_entity",
    "encode_metadata",
    "iter_metadata_entities",
]
