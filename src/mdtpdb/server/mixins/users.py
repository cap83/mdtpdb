"""Server facade for catalog-owned user and authentication operations."""

from __future__ import annotations

from contextlib import contextmanager


class ServerUserMixin:
    """Thin server facade over the catalog identity API."""

    def users_configured(self) -> bool:
        return self.catalog.users_configured()

    def is_superuser(self, user: str | None) -> bool:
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
        return self.catalog.authenticate(user, password)
