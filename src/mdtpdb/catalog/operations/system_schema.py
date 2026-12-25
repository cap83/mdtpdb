# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""System schema ownership for MDTPDB compatibility types."""

from __future__ import annotations

from mdtpdb.catalog.metadata.model import (
    SYSTEM_SCHEMA,
    Metadata,
    SchemaMetadata,
)
from mdtpdb.catalog.system_types import SYSTEM_TYPE_RESERVED_NAMES
from mdtpdb.runtime.logger import log

# The embedded PostgreSQL catalog has this bootstrap superuser role.  Using a
# valid role keeps the schema visible through information_schema joins.
SYSTEM_SCHEMA_OWNER_OID = 10


def ensure_system_types(catalog=None) -> bool:
    """Ensure every database has the ``mdp`` system schema and move enum
    types into it.

    Returns True when the catalog tree changed.  The caller persists through
    the catalog service in the same transaction as the surrounding bootstrap.
    """

    metadata = Metadata.get()
    changed = False
    for database in metadata.databases.values():
        schema = database.schemas.get(SYSTEM_SCHEMA)
        if schema is None:
            schema = database.add_schema(
                SchemaMetadata(
                    database_id=0,
                    name=SYSTEM_SCHEMA,
                    owner_oid=SYSTEM_SCHEMA_OWNER_OID,
                )
            )
            changed = True
        for other in list(database.schemas.values()):
            if other is schema or other.name == SYSTEM_SCHEMA:
                continue
            for enum_type in list(other.enum_types.values()):
                if enum_type.name.lower() in SYSTEM_TYPE_RESERVED_NAMES:
                    log.warning(
                        "catalog: enum type '%s.%s' is left in place; "
                        "its name is reserved for a system type",
                        other.name,
                        enum_type.name,
                    )
                    continue
                existing = schema.enum_types.get(enum_type.name)
                if existing is not None and existing is not enum_type:
                    # Never silently merge two different types with the same
                    # name.  The caller can rename one explicitly.
                    continue
                other.enum_types.pop(enum_type.name, None)
                schema.add_enum_type(enum_type)
                changed = True
    return changed
