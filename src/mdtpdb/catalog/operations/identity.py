# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog-owned user, password and authorization operations."""

from __future__ import annotations

from mdtpdb.catalog.metadata.model import MetadataObject, UserMetadata
from mdtpdb.runtime.auth import hash_password, verify_password
from mdtpdb.runtime.logger import log
from mdtpdb.sql.rewrite import RewriteError


class CatalogIdentityService:
    """User identity operations on the authoritative catalog write model."""

    def __init__(self, catalog) -> None:
        self.catalog = catalog
        self._auth_open_warned = False

    def _users(self) -> list[UserMetadata]:
        catalog = MetadataObject.catalog
        if catalog is None:
            return []
        return catalog.get_all(UserMetadata)

    def users_configured(self) -> bool:
        with self.catalog._lock:
            return bool(self._users())

    def is_superuser(self, user: str | None) -> bool:
        if not user:
            return False
        with self.catalog._lock:
            return any(
                candidate.is_superuser
                and candidate.name.lower() == user.lower()
                for candidate in self._users()
            )

    def user_must_change_password(self, user: str | None) -> bool:
        if not user:
            return False
        with self.catalog._lock:
            return any(
                candidate.name == user and candidate.must_change_password
                for candidate in self._users()
            )

    def create_user(
        self,
        name: str,
        password: str,
        is_superuser: bool = False,
        update: bool = False,
    ) -> dict:
        """Create (or update) a user with a PBKDF2 password hash."""
        name = (name or "").strip()
        if not name or len(name) > 64:
            raise ValueError("user name must be 1..64 characters")
        if not all(ch.isalnum() or ch in "_.-" for ch in name):
            raise ValueError(
                "user name may contain letters, digits, '_', '.' and '-'"
            )
        if len(password or "") < 8:
            raise ValueError("password must be at least 8 characters")

        with self.catalog._lock:
            users = self._users()
            existing = next(
                (user for user in users if user.name == name),
                None,
            )
            if existing is not None and not update:
                raise ValueError(
                    f"user '{name}' already exists; use update=True"
                )

            if existing is None:
                existing = UserMetadata(
                    name=name,
                    password_hash=hash_password(password),
                    is_superuser=bool(is_superuser),
                    must_change_password=True,
                )
                created = True
                updated = False
            else:
                existing.password_hash = hash_password(password)
                existing.is_superuser = bool(is_superuser)
                existing.must_change_password = True
                created = False
                updated = True

            self.catalog._persist()

        log.info(
            "catalog: %s user '%s' (superuser=%s)",
            "created" if created else "updated",
            name,
            bool(is_superuser),
        )
        return {
            "user": name,
            "created": created,
            "updated": updated,
            "superuser": bool(is_superuser),
            "must_change_password": True,
        }

    def change_password(
        self,
        target: str,
        new_password: str,
        requester: str | None,
    ) -> dict:
        """Change a password; a regular user may change only their own."""
        if not new_password or len(new_password) < 8:
            raise ValueError("password must be at least 8 characters")
        target = (target or "").strip()
        if not target:
            raise ValueError("user name is required")

        with self.catalog._lock:
            users = self._users()
            user = next(
                (candidate for candidate in users if candidate.name == target),
                None,
            )
            if user is None:
                raise LookupError(f"user '{target}' does not exist")
            requester_obj = next(
                (
                    candidate
                    for candidate in users
                    if requester
                    and candidate.name.lower() == requester.lower()
                ),
                None,
            )
            if not (
                requester_obj is not None and requester_obj.is_superuser
            ):
                if not requester or requester.lower() != target.lower():
                    raise RewriteError(
                        "permission denied to change another user's password",
                        "42501",
                    )

            user.password_hash = hash_password(new_password)
            user.must_change_password = False
            self.catalog._persist()

        log.info("catalog: changed password for user '%s'", target)
        return {
            "user": target,
            "password_changed": True,
            "must_change_password": False,
        }

    def authenticate(self, user: str, password: str) -> bool:
        """Check login/password against the authoritative user catalog."""
        with self.catalog._lock:
            users = list(self._users())
            if not users:
                if not self._auth_open_warned:
                    log.warning(
                        "catalog: no users configured — authentication is open; "
                        "set MDTPDB_USER/MDTPDB_PASSWORD to enable passwords"
                    )
                    self._auth_open_warned = True
                return True

            for candidate in users:
                if candidate.name != user:
                    continue
                if candidate.password_hash is None:
                    return True
                return verify_password(password or "", candidate.password_hash)
            return False
