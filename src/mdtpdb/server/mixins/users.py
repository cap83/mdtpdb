"""Server user catalogue and authentication operations."""

from __future__ import annotations

from contextlib import contextmanager

from mdtpdb.catalog.metadata import MetadataObject, UserMetadata
from mdtpdb.core.auth import hash_password, verify_password
from mdtpdb.core.logger import log
from mdtpdb.sql.rewrite import RewriteError


class ServerUserMixin:
    """Server mixin for user creation, password changes and authentication."""

    def users_configured(self) -> bool:
        with self._lock:
            return bool(self.metadata.users) if self.metadata else False

    def is_superuser(self, user: str | None) -> bool:
        if not user or not self.metadata:
            return False

        with self._lock:
            return any(
                candidate.is_superuser
                and candidate.name.lower() == user.lower()
                for candidate in self.metadata.users
            )

    @contextmanager
    def _metadata_write_lock(self):
        """All metadata writers take catalog lock first, then server lock."""
        catalog = getattr(self, "catalog", None)
        catalog_lock = getattr(catalog, "write_lock", None)
        if callable(catalog_lock):
            catalog_lock = catalog_lock()
        else:
            catalog_lock = getattr(catalog, "_lock", None)
        if catalog_lock is None:
            with self._lock:
                yield
        else:
            with catalog_lock:
                with self._lock:
                    yield

    def create_user(
        self,
        name: str,
        password: str,
        is_superuser: bool = False,
        update: bool = False,
    ) -> dict:
        """Create (or update) a catalog user with a PBKDF2 password hash."""
        name = (name or "").strip()
        if not name or len(name) > 64:
            raise ValueError("user name must be 1..64 characters")
        if not all(ch.isalnum() or ch in "_.-" for ch in name):
            raise ValueError(
                "user name may contain letters, digits, '_', '.' and '-'"
            )
        if len(password or "") < 8:
            raise ValueError("password must be at least 8 characters")

        with self._metadata_write_lock():
            catalog = MetadataObject.catalog
            if catalog is None:
                raise RuntimeError("catalog is not initialized")

            existing = next(
                (
                    user
                    for user in catalog.get_all(UserMetadata)
                    if user.name == name
                ),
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

            self.repository.save_changes()
            self.metadata.users = catalog.get_all(UserMetadata)
            self.publish_metadata()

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

    def user_must_change_password(self, user: str | None) -> bool:
        if not user:
            return False
        with self._lock:
            return any(
                candidate.name == user and candidate.must_change_password
                for candidate in (self.metadata.users if self.metadata else [])
            )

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

        with self._metadata_write_lock():
            catalog = MetadataObject.catalog
            if catalog is None:
                raise RuntimeError("catalog is not initialized")
            user = next(
                (
                    candidate
                    for candidate in catalog.get_all(UserMetadata)
                    if candidate.name == target
                ),
                None,
            )
            if user is None:
                raise LookupError(f"user '{target}' does not exist")
            if not self.is_superuser(requester):
                if not requester or requester.lower() != target.lower():
                    raise RewriteError(
                        "permission denied to change another user's password",
                        "42501",
                    )

            user.password_hash = hash_password(new_password)
            user.must_change_password = False
            self.repository.save_changes()
            self.publish_metadata()

        log.info("catalog: changed password for user '%s'", target)
        return {
            "user": target,
            "password_changed": True,
            "must_change_password": False,
        }

    def authenticate(self, user: str, password: str) -> bool:
        """
        Check login/password against the user catalog.

        While the catalog has no users, login is open: otherwise a fresh
        server could not be connected to at all. Once a user is
        created (for example via MDTPDB_USER), password verification turns on.
        """
        with self._lock:
            # Use the published snapshot, not the global catalog that is
            # temporarily reset by repository.load(). This avoids a transient
            # authentication failure while GRANT/CREATE USER is refreshing.
            users = list(self.metadata.users) if self.metadata else []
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
