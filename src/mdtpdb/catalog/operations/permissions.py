# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog permissions, roles, grants and ownership operations.

The service is a transitional extraction from CatalogService; low-level
metadata mutations remain delegated through the catalog object so existing
callers keep the same behavior.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from mdtpdb.catalog.api.commands import (
    AlterDefaultPrivileges,
    AlterOwner,
    Grant,
    ReassignOwned,
)
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.model import (
    DatabaseMetadata,
    DefaultPrivilegeMetadata,
    GrantMetadata,
    Metadata,
    MetadataObject,
    RoleMetadata,
    RoleUserMetadata,
    UserMetadata,
)
from mdtpdb.sql.text import lookup_name
from mdtpdb.sql.rewrite import PermissionChecker, RewriteError

if TYPE_CHECKING:
    from mdtpdb.catalog.operations.service import CatalogService


class CatalogPermissionsService:
    """Catalog role, grant, owner and default-privilege workflows."""

    def __init__(self, catalog: CatalogService) -> None:
        self.catalog = catalog

    def _requester_oids(self, user: str | None) -> set[int]:
        if not user:
            return set()
        requester = self.catalog._user(user)
        if requester is None:
            return set()
        oids = {requester.oid}
        catalog = MetadataObject.catalog
        role_ids = {
            membership.role_id
            for membership in catalog.get_all(RoleUserMetadata)
            if membership.user_id == requester.id
        }
        oids.update(
            role.oid
            for role in catalog.get_all(RoleMetadata)
            if role.id in role_ids
        )
        return oids

    def _require_owner_or_superuser(self, user: str | None, obj) -> None:
        if not user:
            return
        requester = self.catalog._user(user)
        if requester is not None and requester.is_superuser:
            return
        if obj is not None and getattr(obj, "owner_oid", 0) in self.catalog._requester_oids(user):
            return
        raise CatalogError(
            "permission denied: only the object owner or a superuser "
            "may change ownership"
        )

    def _principal(self, name: str | None, requester: str | None):
        if not name:
            raise CatalogError("owner name is required")
        if name.lower() in ("current_user", "session_user", "current_role"):
            name = requester
        if not name:
            raise CatalogError("current_user is not available")
        principal = self.catalog._user(name) or self.catalog._role(name)
        if principal is None:
            raise CatalogError(f"user or role '{name}' does not exist")
        return principal

    def _alter_owner(
        self,
        command: AlterOwner,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        kind = command.kind.lower()
        parts = command.parts

        if kind == "database":
            if len(parts) != 1:
                raise CatalogError("ALTER DATABASE OWNER: expected database name")
            target = lookup_name(Metadata.get().databases, parts[0])
            if target is None:
                raise CatalogError(f"database '{parts[0]}' not found")
        elif kind == "schema":
            if len(parts) == 2:
                database = lookup_name(Metadata.get().databases, parts[0])
                if database is None:
                    raise CatalogError(f"database '{parts[0]}' not found")
                schema_name = parts[1]
            elif len(parts) == 1:
                database = self.catalog._database(database_hint)
                schema_name = parts[0]
            else:
                raise CatalogError(
                    "ALTER SCHEMA OWNER: expected [db.]schema"
                )
            target = lookup_name(database.schemas, schema_name)
            if target is None:
                raise CatalogError(
                    f"schema '{schema_name}' not found in database "
                    f"'{database.name}'"
                )
        elif kind in ("table", "view"):
            database, schema, name = self.catalog._table_scope(parts, database_hint)
            if kind == "table":
                target = lookup_name(schema.tables, name)
            else:
                target = lookup_name(schema.views, name)
            if target is None:
                raise CatalogError(f"{kind} '{schema.name}.{name}' does not exist")
        else:
            raise CatalogError(f"ALTER {kind.upper()} OWNER is not supported")

        self.catalog._require_owner_or_superuser(user, target)
        principal = self.catalog._principal(command.owner, user)
        if target.owner_oid != principal.oid:
            target.owner_oid = principal.oid
            self.catalog._persist()
        return None

    def _reassign_owned(
        self,
        command: ReassignOwned,
        user: str | None = None,
    ) -> None:
        self.catalog._require_superuser(user, "REASSIGN OWNED")
        old_owner = self.catalog._principal(command.old_owner, user)
        new_owner = self.catalog._principal(command.new_owner, user)
        if old_owner.oid == new_owner.oid:
            return None

        changed = 0
        metadata = Metadata.get()
        for database in metadata.databases.values():
            if database.owner_oid == old_owner.oid:
                database.owner_oid = new_owner.oid
                changed += 1
            for schema in database.schemas.values():
                if schema.owner_oid == old_owner.oid:
                    schema.owner_oid = new_owner.oid
                    changed += 1
                for table in schema.tables.values():
                    if table.owner_oid == old_owner.oid:
                        table.owner_oid = new_owner.oid
                        changed += 1
                for view in schema.views.values():
                    if view.owner_oid == old_owner.oid:
                        view.owner_oid = new_owner.oid
                        changed += 1

        if changed:
            self.catalog._persist()
        return None

    def _grant(
        self,
        command: Grant,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        self.catalog._require_superuser(
            user,
            "GRANT/REVOKE" if not command.revoke else "REVOKE",
        )
        db, schema, target, object_kind = self.catalog._grant_target(command, database_hint)

        catalog = MetadataObject.catalog
        subject = self.catalog._grantee(command.user)
        if subject is None:
            raise CatalogError(
                f"user or role '{command.user}' does not exist"
            )

        existing = {
            (grant.object_oid, grant.privilege.upper())
            for grant in catalog.get_all(GrantMetadata)
            if grant.subject_oid == subject.oid
        }

        # CONNECT on the database grants the right to request more resources.
        allowed = ("SELECT", "INSERT", "UPDATE", "CREATE", "DELETE", "CONNECT", "ALL")

        if command.revoke:
            names = {name.upper() for name in command.privileges}
            remove_all = "ALL" in names
            removed = 0
            for grant in list(catalog.get_all(GrantMetadata)):
                if grant.subject_oid != subject.oid:
                    continue
                if grant.object_oid != target.oid:
                    continue
                if not remove_all and grant.privilege.upper() not in names:
                    continue
                self.catalog._remove_entity(grant)
                removed += 1
            if removed:
                self.catalog._refresh_identity()
                self.catalog._persist()
            return None

        for privilege in command.privileges:
            name = privilege.upper()
            if name not in allowed:
                raise CatalogError(
                    f"privilege '{name}' is not supported "
                    f"(allowed: {', '.join(allowed)})"
                )
            if (target.oid, name) in existing:
                continue
            GrantMetadata(
                subject_oid=subject.oid,
                object_kind=object_kind,
                object_oid=target.oid,
                privilege=name,
            )

        self.catalog._refresh_identity()
        self.catalog._persist()
        return None

    def _role(self, name: str | None):
        if not name:
            return None
        return next(
            (
                role
                for role in MetadataObject.catalog.get_all(RoleMetadata)
                if role.name.lower() == name.lower()
            ),
            None,
        )

    def _grantee(self, name: str | None):
        user = self.catalog._user(name)
        if user is not None:
            return user
        return self.catalog._role(name)

    @staticmethod
    def _role_name(name: str) -> str:
        name = (name or "").strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", name):
            raise CatalogError(
                "role name must start with a letter or underscore and "
                "contain only letters, digits, '_', '.' or '-'"
            )
        return name

    def _owned_object_names(self, owner_oid: int) -> list[str]:
        owned: list[str] = []
        for database in Metadata.get().databases.values():
            if database.owner_oid == owner_oid:
                owned.append(f"database {database.name}")
            for schema in database.schemas.values():
                if schema.owner_oid == owner_oid:
                    owned.append(f"schema {database.name}.{schema.name}")
                for table in schema.tables.values():
                    if table.owner_oid == owner_oid:
                        owned.append(f"table {schema.name}.{table.name}")
                for view in schema.views.values():
                    if view.owner_oid == owner_oid:
                        owned.append(f"view {schema.name}.{view.name}")
        return owned

    def create_role(self, name: str, user: str | None = None) -> dict:
        self.catalog._require_superuser(user, "CREATE ROLE")
        name = self.catalog._role_name(name)
        if self.catalog._user(name) is not None or self.catalog._role(name) is not None:
            raise CatalogError(f"role or user '{name}' already exists")
        RoleMetadata(name=name)
        self.catalog._refresh_identity()
        self.catalog._persist()
        return {"role": name, "created": True}

    def drop_role(
        self,
        name: str,
        if_exists: bool = False,
        user: str | None = None,
    ) -> dict:
        self.catalog._require_superuser(user, "DROP ROLE")
        role = self.catalog._role(name)
        if role is None:
            if if_exists:
                return {"role": name, "dropped": False}
            raise CatalogError(f"role '{name}' does not exist")

        catalog = MetadataObject.catalog

        # PostgreSQL refuses to drop a role that still owns objects. Leaving
        # owner_oid pointing at a removed role would silently lock the object
        # away from every non-superuser.
        owned = self._owned_object_names(role.oid)
        if owned:
            raise CatalogError(
                f"role '{role.name}' owns objects; REASSIGN OWNED first: "
                + ", ".join(owned[:5])
            )

        for membership in list(catalog.get_all(RoleUserMetadata)):
            if membership.role_id == role.id:
                self.catalog._remove_entity(membership)
        for grant in list(catalog.get_all(GrantMetadata)):
            if grant.subject_oid == role.oid:
                self.catalog._remove_entity(grant)
        for default in list(catalog.get_all(DefaultPrivilegeMetadata)):
            if default.subject_oid == role.oid or default.owner_oid == role.oid:
                self.catalog._remove_entity(default)
        self.catalog._remove_entity(role)
        self.catalog._refresh_identity()
        self.catalog._persist()
        return {"role": role.name, "dropped": True}

    def drop_user(
        self,
        name: str,
        if_exists: bool = False,
        user: str | None = None,
    ) -> dict:
        self.catalog._require_superuser(user, "DROP USER")
        target = self.catalog._user(name)
        if target is None:
            if if_exists:
                return {"user": name, "dropped": False}
            raise CatalogError(f"user '{name}' does not exist")
        if user and target.name.lower() == user.lower():
            raise CatalogError("current user cannot be dropped")

        owned = self._owned_object_names(target.oid)
        if owned:
            raise CatalogError(
                f"user '{target.name}' owns objects; REASSIGN OWNED first: "
                + ", ".join(owned[:5])
            )

        catalog = MetadataObject.catalog
        for membership in list(catalog.get_all(RoleUserMetadata)):
            if membership.user_id == target.id:
                self.catalog._remove_entity(membership)
        for grant in list(catalog.get_all(GrantMetadata)):
            if grant.subject_oid == target.oid:
                self.catalog._remove_entity(grant)
        for default in list(catalog.get_all(DefaultPrivilegeMetadata)):
            if default.subject_oid == target.oid or default.owner_oid == target.oid:
                self.catalog._remove_entity(default)
        self.catalog._remove_entity(target)
        self.catalog._refresh_identity()
        self.catalog._persist()
        return {"user": target.name, "dropped": True}

    def grant_role(
        self,
        role_name: str,
        user_name: str,
        user: str | None = None,
    ) -> dict:
        self.catalog._require_superuser(user, "GRANT ROLE")
        role = self.catalog._role(role_name)
        member = self.catalog._user(user_name)
        if role is None:
            raise CatalogError(f"role '{role_name}' does not exist")
        if member is None:
            raise CatalogError(f"user '{user_name}' does not exist")
        for membership in MetadataObject.catalog.get_all(RoleUserMetadata):
            if membership.role_id == role.id and membership.user_id == member.id:
                return {"role": role.name, "user": member.name, "granted": True}
        RoleUserMetadata(user_id=member.id, role_id=role.id)
        self.catalog._refresh_identity()
        self.catalog._persist()
        return {"role": role.name, "user": member.name, "granted": True}

    def revoke_role(
        self,
        role_name: str,
        user_name: str,
        user: str | None = None,
    ) -> dict:
        self.catalog._require_superuser(user, "REVOKE ROLE")
        role = self.catalog._role(role_name)
        member = self.catalog._user(user_name)
        if role is None:
            raise CatalogError(f"role '{role_name}' does not exist")
        if member is None:
            raise CatalogError(f"user '{user_name}' does not exist")
        removed = 0
        for membership in list(
            MetadataObject.catalog.get_all(RoleUserMetadata)
        ):
            if membership.role_id == role.id and membership.user_id == member.id:
                self.catalog._remove_entity(membership)
                removed += 1
        if removed:
            self.catalog._refresh_identity()
            self.catalog._persist()
        return {
            "role": role.name,
            "user": member.name,
            "revoked": bool(removed),
        }

    def _user(self, name: str | None):
        if not name:
            return None

        return next(
            (
                user
                for user in MetadataObject.catalog.get_all(UserMetadata)
                if user.name.lower() == name.lower()
            ),
            None,
        )

    def _alter_default_privileges(
        self,
        command: AlterDefaultPrivileges,
        database_hint: str | None,
        user: str | None,
    ) -> None:
        database = self.catalog._database(database_hint)

        owner_name = command.owner or user
        if not owner_name:
            raise CatalogError(
                "ALTER DEFAULT PRIVILEGES requires an authenticated user "
                "or FOR ROLE"
            )

        owner = self.catalog._user(owner_name)
        if owner is None:
            raise CatalogError(f"user '{owner_name}' does not exist")

        requester = self.catalog._user(user)
        if command.owner is not None:
            if requester is None or (
                owner.oid != requester.oid and not requester.is_superuser
            ):
                raise CatalogError(
                    "permission denied to alter default privileges for "
                    f"role '{owner_name}'"
                )

        if not command.privileges:
            raise CatalogError("ALTER DEFAULT PRIVILEGES: privileges are required")
        if not command.grantees:
            raise CatalogError("ALTER DEFAULT PRIVILEGES: grantee is required")

        grantees = []
        for name in command.grantees:
            grantee = self.catalog._grantee(name)
            if grantee is None:
                raise CatalogError(
                    f"user or role '{name}' does not exist"
                )
            grantees.append(grantee)

        if command.schemas:
            schema_ids = []
            for name in command.schemas:
                schema = lookup_name(database.schemas, name)
                if schema is None:
                    raise CatalogError(
                        f"schema '{name}' not found in database "
                        f"'{database.name}'"
                    )
                schema_ids.append(schema.oid)
        else:
            schema_ids = [0]

        allowed = {
            "table": ["SELECT", "INSERT", "UPDATE", "DELETE"],
            "schema": ["USAGE", "CREATE"],
        }[command.object_kind]

        privileges = []
        for privilege in command.privileges:
            name = privilege.upper().strip()
            if name in ("ALL", "ALL PRIVILEGES"):
                privileges.extend(allowed)
                continue
            if name not in allowed:
                raise CatalogError(
                    f"privilege '{name}' is not supported for "
                    f"{command.object_kind}s "
                    f"(allowed: {', '.join(allowed)})"
                )
            privileges.append(name)

        # De-duplicate while preserving order.
        privileges = list(dict.fromkeys(privileges))
        grantee_oids = {grantee.oid for grantee in grantees}

        catalog = MetadataObject.catalog
        defaults = [
            default
            for default in catalog.get_all(DefaultPrivilegeMetadata)
            if default.owner_oid == owner.oid
            and default.database_oid == database.oid
            and default.object_kind == command.object_kind
        ]

        if command.revoke:
            removed = 0
            for default in defaults:
                if (
                    default.schema_oid in schema_ids
                    and default.subject_oid in grantee_oids
                    and default.privilege.upper() in privileges
                ):
                    self.catalog._remove_entity(default)
                    removed += 1

            if removed:
                self.catalog._refresh_identity()
                self.catalog._persist()
            return None

        existing = {
            (
                default.owner_oid,
                default.database_oid,
                default.schema_oid,
                default.object_kind,
                default.subject_oid,
                default.privilege.upper(),
            )
            for default in defaults
        }

        for schema_id in schema_ids:
            for grantee in grantees:
                for privilege in privileges:
                    key = (
                        owner.oid,
                        database.oid,
                        schema_id,
                        command.object_kind,
                        grantee.oid,
                        privilege,
                    )
                    if key in existing:
                        continue

                    DefaultPrivilegeMetadata(
                        owner_oid=owner.oid,
                        database_oid=database.oid,
                        schema_oid=schema_id,
                        object_kind=command.object_kind,
                        subject_oid=grantee.oid,
                        privilege=privilege,
                        grantable=command.grantable,
                    )

        self.catalog._refresh_identity()
        self.catalog._persist()
        return None

    def _apply_default_privileges(
        self,
        database,
        schema,
        obj,
        object_kind: str,
        user: str | None,
    ) -> None:
        """Grant default privileges to a newly created object."""
        owner = self.catalog._user(user)
        if owner is None:
            return

        catalog = MetadataObject.catalog
        defaults = [
            default
            for default in catalog.get_all(DefaultPrivilegeMetadata)
            if default.owner_oid == owner.oid
            and default.database_oid == database.oid
            and default.object_kind == object_kind
            and default.schema_oid in (0, schema.oid)
        ]
        if not defaults:
            return

        existing = {
            (grant.subject_oid, grant.object_oid, grant.privilege.upper())
            for grant in catalog.get_all(GrantMetadata)
        }

        for default in defaults:
            key = (default.subject_oid, obj.oid, default.privilege.upper())
            if key in existing:
                continue

            GrantMetadata(
                subject_oid=default.subject_oid,
                object_kind=object_kind,
                object_oid=obj.oid,
                privilege=default.privilege,
                grantable=default.grantable,
            )
            existing.add(key)

    def _grant_target(self, command: Grant, database_hint: str | None):
        """Grant target: (database, schema|None, object, object kind)."""
        if command.object_kind == "database":
            name = command.parts[0] if command.parts else None
            if not name:
                raise CatalogError("GRANT ON DATABASE: name is required")

            database = lookup_name(Metadata.get().databases, name)
            if database is None:
                raise CatalogError(f"database '{name}' not found")

            return database, None, database, "database"

        if command.object_kind == "schema":
            if len(command.parts) >= 2:
                database_name, schema_name = command.parts[0], command.parts[1]
                database = lookup_name(Metadata.get().databases, database_name)
                if database is None:
                    raise CatalogError(f"database '{database_name}' not found")
            else:
                if not command.parts:
                    raise CatalogError("GRANT ON SCHEMA: name is required")
                database = self.catalog._database(database_hint)
                schema_name = command.parts[0]

            schema = lookup_name(database.schemas, schema_name)
            if schema is None:
                raise CatalogError(
                    f"schema '{schema_name}' not found in database "
                    f"'{database.name}'"
                )

            return database, schema, schema, "schema"

        database, schema, table_name = self.catalog._table_scope(
            command.parts, database_hint
        )
        table = lookup_name(schema.tables, table_name)
        if table is not None:
            return database, schema, table, "table"

        if command.object_kind == "view" or table is None:
            view = lookup_name(schema.views, table_name)
            if view is not None:
                return database, schema, view, "view"

        raise CatalogError(
            f"table or view '{schema.name}.{table_name}' is not registered"
        )

    def _require_superuser(self, user: str | None, action: str) -> None:
        # No user means the open/bootstrap mode (tests and a catalog without
        # users). Production SQL always passes an authenticated user.
        if not user:
            return
        requester = self.catalog._user(user)
        if requester is not None and requester.is_superuser:
            return
        raise CatalogError(f"permission denied: {action} requires a superuser")

    def _authorize(
        self,
        user: str | None,
        privileges,
        database,
        schema,
        obj=None,
    ) -> None:
        if not user:
            return

        checker = PermissionChecker(Metadata.get(), user)
        try:
            checker.check(privileges, database, schema, obj)
        except RewriteError as exc:
            raise CatalogError(str(exc)) from exc

    def _require_object_owner(
        self,
        user: str | None,
        obj,
        action: str,
    ) -> None:
        if not user:
            return
        requester = self.catalog._user(user)
        if requester is not None and requester.is_superuser:
            return
        if obj is not None and getattr(obj, "owner_oid", 0) in self.catalog._requester_oids(user):
            return
        raise CatalogError(
            f"permission denied: only the object owner or a superuser may {action}"
        )
