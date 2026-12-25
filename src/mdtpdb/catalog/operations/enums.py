# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog operations for named PostgreSQL/DuckDB ENUM types."""

from __future__ import annotations

from mdtpdb.catalog.api.commands import (
    AlterEnumTypeAddValue,
    CreateEnumType,
    DropEnumType,
)
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.enum_types import (
    duckdb_enum_type,
    enum_labels_from_type,
    inline_enum_type_name,
    replace_enum_in_type,
)
from mdtpdb.catalog.metadata.model import (
    EnumTypeMetadata,
    Metadata,
    MetadataObject,
)
from mdtpdb.catalog.metadata.sequence_manager import SequenceManager
from mdtpdb.sql.text import lookup_name


class CatalogEnumTypeService:
    """Named enum type DDL and the inline-ENUM auto-registration bridge."""

    def __init__(self, catalog) -> None:
        self.catalog = catalog

    def _scope(self, parts, database_hint):
        return self.catalog._table_scope(parts, database_hint)

    def _owner_oid(self, user):
        owner = self.catalog._user(user)
        return owner.oid if owner is not None else 0

    def create(self, command: CreateEnumType, database_hint, user=None):
        database, schema, name = self._scope(command.parts, database_hint)
        self.catalog._authorize(user, ("CREATE",), database, schema)
        labels = list(command.labels)
        self._validate_labels(labels)
        existing = lookup_name(schema.enum_types, name)
        if existing is not None:
            if command.if_not_exists:
                return None
            raise CatalogError(f"type '{schema.name}.{name}' already exists")
        enum_type = EnumTypeMetadata(
            schema_id=schema.id,
            name=name,
            labels=labels,
            array_oid=0,
            owner_oid=self._owner_oid(user),
        )
        enum_type.array_oid = SequenceManager.next_oid()
        schema.add_enum_type(enum_type)
        self.catalog._persist()
        return None

    def drop(self, command: DropEnumType, database_hint, user=None):
        database, schema, name = self._scope(command.parts, database_hint)
        enum_type = lookup_name(schema.enum_types, name)
        if enum_type is None:
            if command.if_exists:
                return None
            raise CatalogError(f"type '{schema.name}.{name}' does not exist")
        self.catalog._require_object_owner(user, enum_type, "DROP TYPE")
        self._assert_unused(database, enum_type)
        schema.enum_types.pop(enum_type.name, None)
        catalog = MetadataObject.catalog
        if catalog is not None:
            catalog.remove(enum_type)
        self.catalog._persist()
        return None

    def add_value(self, command: AlterEnumTypeAddValue, database_hint, user=None):
        database, schema, name = self._scope(command.parts, database_hint)
        enum_type = lookup_name(schema.enum_types, name)
        if enum_type is None:
            raise CatalogError(f"type '{schema.name}.{name}' does not exist")
        self.catalog._require_object_owner(user, enum_type, "ALTER TYPE")
        self._validate_labels([command.value])
        old_labels = list(enum_type.labels)
        if command.value in old_labels:
            if command.if_not_exists:
                return None
            raise CatalogError(
                f"enum label {command.value!r} already exists in type "
                f"'{schema.name}.{name}'"
            )
        new_labels = list(old_labels)
        if command.position is None:
            new_labels.append(command.value)
        else:
            if command.relative not in old_labels:
                raise CatalogError(
                    f"enum label {command.relative!r} does not exist in type "
                    f"'{schema.name}.{name}'"
                )
            index = old_labels.index(command.relative)
            if command.position == "after":
                index += 1
            new_labels.insert(index, command.value)
        enum_type.labels = new_labels
        self._rewrite_columns(database, old_labels, new_labels)
        self.catalog._persist()
        return None

    def ensure_for_table(self, database, schema, table, *, persist=True):
        """Register a named type for every enum-typed column of ``table``."""

        created = False
        changed = False
        for column in table.columns:
            parsed = enum_labels_from_type(column.data_type)
            if parsed is None:
                continue
            labels, is_array = parsed
            enum_type = self.find_in_database(database, labels)
            if enum_type is None:
                enum_type = self._create_inline(
                    database,
                    schema,
                    labels,
                    owner_oid=getattr(table, "owner_oid", 0),
                )
                created = True
            canonical = duckdb_enum_type(labels, array=is_array)
            if column.data_type != canonical:
                column.data_type = canonical
                changed = True
        if changed:
            self.catalog._touch(table)
        if persist and (created or changed):
            self.catalog._persist()
        return created

    def ensure_inline(
        self, database, schema, labels, *, persist=True, owner_oid=0
    ):
        labels = list(labels)
        self._validate_labels(labels)
        enum_type = self.find_in_database(database, labels)
        if enum_type is not None:
            return enum_type
        enum_type = self._create_inline(
            database, schema, labels, owner_oid=owner_oid
        )
        if persist:
            self.catalog._persist()
        return enum_type

    def find_in_database(self, database, labels):
        wanted = list(labels)
        for schema in database.schemas.values():
            for enum_type in schema.enum_types.values():
                if list(enum_type.labels) == wanted:
                    return enum_type
        return None

    def _create_inline(self, database, schema, labels, *, owner_oid=0):
        name = inline_enum_type_name(labels)
        candidate = name
        suffix = 1
        while lookup_name(schema.enum_types, candidate) is not None:
            existing = lookup_name(schema.enum_types, candidate)
            if list(existing.labels) == list(labels):
                return existing
            suffix += 1
            candidate = f"{name}_{suffix}"
        enum_type = EnumTypeMetadata(
            schema_id=schema.id,
            name=candidate,
            labels=list(labels),
            array_oid=0,
            owner_oid=owner_oid,
        )
        enum_type.array_oid = SequenceManager.next_oid()
        schema.add_enum_type(enum_type)
        return enum_type

    def _rewrite_columns(self, database, old_labels, new_labels):
        for schema in database.schemas.values():
            for table in schema.tables.values():
                changed = False
                for column in table.columns:
                    parsed = enum_labels_from_type(column.data_type)
                    if parsed is None:
                        continue
                    labels, is_array = parsed
                    if labels != list(old_labels):
                        continue
                    column.data_type = duckdb_enum_type(
                        new_labels, array=is_array
                    )
                    changed = True
                if changed:
                    self.catalog._touch(table)

    def _assert_unused(self, database, enum_type):
        wanted = list(enum_type.labels)
        for schema in database.schemas.values():
            for table in schema.tables.values():
                for column in table.columns:
                    parsed = enum_labels_from_type(column.data_type)
                    if parsed is not None and parsed[0] == wanted:
                        raise CatalogError(
                            f"type '{schema.name}.{enum_type.name}' is used by "
                            f"column '{table.name}.{column.name}'"
                        )

    @staticmethod
    def _validate_labels(labels):
        if not labels:
            raise CatalogError("ENUM type requires at least one label")
        seen = set()
        for label in labels:
            if not isinstance(label, str):
                raise CatalogError("ENUM label must be a string")
            if label in seen:
                raise CatalogError(f"duplicate ENUM label {label!r}")
            seen.add(label)
