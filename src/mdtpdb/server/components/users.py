# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server facade for catalog-owned user and authentication operations."""

from __future__ import annotations

from contextlib import contextmanager

from mdtpdb.runtime.auth import verify_password
from mdtpdb.runtime.logger import log


class ServerUserMixin:
    """Thin server facade over the catalog identity API."""

    def _local_identity_users(self):
        """Return users from the coordinator read model, if it is installed.

        The catalog service publishes every identity mutation into the
        metadata read model before the coordinator acknowledges it. Reading
        users here keeps authentication independent of the catalog lock while
        large DML statements are being parsed/written, which is critical for
        new connections during bulk loads.
        """
        metadata = getattr(self, "metadata", None)
        if metadata is None:
            return None
        return list(getattr(metadata, "users", ()) or ())

    def users_configured(self) -> bool:
        users = self._local_identity_users()
        if users is not None:
            return bool(users)
        return self.catalog.users_configured()

    def is_superuser(self, user: str | None) -> bool:
        users = self._local_identity_users()
        if users is not None:
            if not user:
                return False
            return any(
                candidate.is_superuser
                and candidate.name.lower() == user.lower()
                for candidate in users
            )
        return self.catalog.is_superuser(user)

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
        return self.catalog.create_user(
            name,
            password,
            is_superuser=is_superuser,
            update=update,
        )

    def drop_user(
        self,
        name: str,
        if_exists: bool = False,
        user: str | None = None,
    ) -> dict:
        return self.catalog.drop_user(
            name,
            if_exists=if_exists,
            user=user,
        )

    def user_must_change_password(self, user: str | None) -> bool:
        users = self._local_identity_users()
        if users is not None:
            if not user:
                return False
            return any(
                candidate.name == user and candidate.must_change_password
                for candidate in users
            )
        return self.catalog.user_must_change_password(user)

    def change_password(
        self,
        target: str,
        new_password: str,
        requester: str | None,
    ) -> dict:
        return self.catalog.change_password(
            target,
            new_password,
            requester,
        )

    def authenticate(self, user: str, password: str) -> bool:
        users = self._local_identity_users()
        if users is None:
            return self.catalog.authenticate(user, password)
        if not users:
            if not getattr(self, "_auth_open_warned", False):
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
