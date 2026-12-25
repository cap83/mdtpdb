# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog-owned startup bootstrap operations."""

from __future__ import annotations

from mdtpdb.catalog.metadata.model import (
    DEFAULT_SCHEMA,
    DatabaseMetadata,
    Metadata,
    MetadataObject,
    SchemaMetadata,
    UserMetadata,
)
from mdtpdb.catalog.operations.system_schema import ensure_system_types
from mdtpdb.runtime.auth import hash_password
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.paths import ensure_writable_dir


class CatalogBootstrapService:
    """Create the initial database/user and fill missing bootstrap ownership."""

    def __init__(self, catalog) -> None:
        self.catalog = catalog

    def bootstrap(
        self,
        *,
        database_name: str,
        database_path: str,
        explicit: bool,
        user_name: str | None,
        password: str | None,
        must_change_password: bool,
    ) -> dict:
        with self.catalog._lock:
            metadata = Metadata.get()
            catalog = MetadataObject.catalog
            if catalog is None:
                raise RuntimeError("catalog is not initialized")

            changed = False
            created_db = None

            # The database is created if the catalog is empty (first run) or if
            # it was explicitly requested via the environment. Otherwise the
            # catalog is untouched.
            if metadata.get_database(database_name) is None and (
                explicit or not metadata.databases
            ):
                ensure_writable_dir(
                    database_path,
                    f"data directory for database '{database_name}'",
                )
                db = metadata.add_database(
                    DatabaseMetadata(
                        name=database_name,
                        location=database_path,
                    )
                )
                db.add_schema(
                    SchemaMetadata(
                        database_id=0,
                        name=DEFAULT_SCHEMA,
                    )
                )
                created_db = db
                log.info(
                    "catalog: bootstrapped database '%s' at '%s'",
                    database_name,
                    database_path,
                )
                changed = True

            if user_name:
                user = next(
                    (
                        u
                        for u in catalog.get_all(UserMetadata)
                        if u.name == user_name
                    ),
                    None,
                )

                if user is None:
                    if not password:
                        log.warning(
                            "MDTPDB_USER is set but MDTPDB_PASSWORD is not; "
                            "skipping user creation"
                        )
                    else:
                        UserMetadata(
                            name=user_name,
                            password_hash=hash_password(password),
                            is_superuser=True,
                            must_change_password=must_change_password,
                        )
                        log.info(
                            "catalog: bootstrapped user '%s'",
                            user_name,
                        )
                        changed = True
                else:
                    # The environment bootstrap password is an initialization
                    # variable, not a way to reset a live account.
                    log.warning(
                        "catalog: user '%s' already exists; bootstrap password "
                        "ignored (use ALTER USER to change it)",
                        user_name,
                    )
                    if not user.is_superuser:
                        user.is_superuser = True
                        log.info(
                            "catalog: promoted bootstrap user '%s' to superuser",
                            user_name,
                        )
                        changed = True

            if user_name:
                owner = next(
                    (
                        u
                        for u in catalog.get_all(UserMetadata)
                        if u.name.lower() == user_name.lower()
                    ),
                    None,
                )
                target_db = created_db or metadata.get_database(database_name)
                if owner is not None and target_db is not None:
                    # Fill ownership on old volumes that predate owner tracking.
                    # Never steal an object that already has a different owner.
                    if target_db.owner_oid == 0:
                        target_db.owner_oid = owner.oid
                        changed = True
                    for schema in target_db.schemas.values():
                        if (
                            schema.name == DEFAULT_SCHEMA
                            and schema.owner_oid == 0
                        ):
                            schema.owner_oid = owner.oid
                            changed = True

            if ensure_system_types(self.catalog):
                changed = True

            if changed:
                self.catalog._persist()
            return {
                "changed": changed,
                "database": database_name,
                "user": user_name,
            }
