# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Read-only lookup indexes for one metadata snapshot.

The metadata service serves many query resolutions against the same snapshot.
This module builds the user/role/grant and enum groups once per snapshot so a
resolve does not scan every user, grant and database on every query.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, TypeVar

from mdtpdb.catalog.enum_types import EnumTypeRef
from mdtpdb.catalog.metadata.model import (
    DefaultPrivilegeMetadata,
    GrantMetadata,
    Metadata,
    RoleMetadata,
    RoleUserMetadata,
    UserMetadata,
)
from mdtpdb.sql.text import folded_name_map, lookup_name

T = TypeVar("T")


@dataclass
class QueryMetadataIndex:
    """Precomputed slices reusable across resolves of one snapshot."""

    users_by_name: dict[str, UserMetadata]
    role_users_by_user_id: dict[int, tuple[RoleUserMetadata, ...]]
    roles_by_id: dict[int, RoleMetadata]
    grants_by_subject_oid: dict[int, tuple[GrantMetadata, ...]]
    default_privileges_by_subject_oid: dict[
        int, tuple[DefaultPrivilegeMetadata, ...]
    ]
    enum_refs: tuple[EnumTypeRef, ...]
    enum_refs_by_database: dict[str, tuple[EnumTypeRef, ...]]
    _folded_names: dict[int, tuple[Mapping[str, object], dict[str, object]]] = (
        field(default_factory=dict, repr=False)
    )

    def lookup(self, mapping: Mapping[str, T], name: str) -> T | None:
        """Case-insensitive name lookup with a cached folded map."""

        if name in mapping:
            return mapping[name]
        entry = self._folded_names.get(id(mapping))
        if entry is None or entry[0] is not mapping:
            folded = folded_name_map(mapping)
            entry = (mapping, folded)
            self._folded_names[id(mapping)] = entry
        return lookup_name(mapping, name, folded=entry[1])

    def enum_refs_for_databases(
        self,
        database_names: set[str],
    ) -> list[EnumTypeRef]:
        """Return enum refs only for the requested databases."""

        wanted = {name.lower() for name in database_names}
        return [
            ref
            for database_name, refs in self.enum_refs_by_database.items()
            if database_name in wanted
            for ref in refs
        ]


def _append_group(groups: dict[object, list], key: object, value) -> None:
    groups.setdefault(key, []).append(value)


def build_query_metadata_index(metadata: Metadata) -> QueryMetadataIndex:
    """Build indexes for a read-only metadata snapshot."""

    users_by_name: dict[str, UserMetadata] = {}
    for user in getattr(metadata, "users", []) or []:
        users_by_name.setdefault(user.name.lower(), user)

    role_users_by_user_id: dict[int, list[RoleUserMetadata]] = {}
    for member in getattr(metadata, "role_users", []) or []:
        _append_group(role_users_by_user_id, member.user_id, member)

    roles_by_id = {
        role.id: role for role in getattr(metadata, "roles", []) or []
    }

    grants_by_subject_oid: dict[int, list[GrantMetadata]] = {}
    for grant in getattr(metadata, "grants", []) or []:
        _append_group(grants_by_subject_oid, grant.subject_oid, grant)

    default_privileges_by_subject_oid: dict[
        int, list[DefaultPrivilegeMetadata]
    ] = {}
    for privilege in getattr(metadata, "default_privileges", []) or []:
        _append_group(
            default_privileges_by_subject_oid,
            privilege.subject_oid,
            privilege,
        )

    enum_refs: list[EnumTypeRef] = []
    enum_groups: dict[str, list[EnumTypeRef]] = {}
    for database_obj in (getattr(metadata, "databases", {}) or {}).values():
        for schema_obj in database_obj.schemas.values():
            for enum_type in getattr(schema_obj, "enum_types", {}).values():
                ref = EnumTypeRef(
                    database_name=database_obj.name,
                    schema_name=schema_obj.name,
                    name=enum_type.name,
                    oid=int(enum_type.oid),
                    array_oid=int(enum_type.array_oid),
                    labels=tuple(enum_type.labels),
                )
                enum_refs.append(ref)
                _append_group(enum_groups, database_obj.name.lower(), ref)

    return QueryMetadataIndex(
        users_by_name=users_by_name,
        role_users_by_user_id={
            key: tuple(value)
            for key, value in role_users_by_user_id.items()
        },
        roles_by_id=roles_by_id,
        grants_by_subject_oid={
            key: tuple(value)
            for key, value in grants_by_subject_oid.items()
        },
        default_privileges_by_subject_oid={
            key: tuple(value)
            for key, value in default_privileges_by_subject_oid.items()
        },
        enum_refs=tuple(enum_refs),
        enum_refs_by_database={
            key: tuple(value) for key, value in enum_groups.items()
        },
    )
