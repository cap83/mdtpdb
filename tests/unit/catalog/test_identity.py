import duckdb
import pytest

from mdtpdb.catalog.api.client import CatalogClient
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.operations.service import CatalogService
from mdtpdb.sql.rewrite import RewriteError


def test_identity_operations_use_catalog_commit_path():
    Metadata.reset()
    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)
    published = []
    service = CatalogService(
        DuckDBMetadataRepository(con),
        lambda: published.append(1),
        default_database="main",
    )
    client = CatalogClient(service)
    try:
        assert client.users_configured() is False
        created = client.create_user(
            "admin",
            "Password1!",
            is_superuser=True,
        )
        assert created["created"] is True
        assert client.users_configured() is True
        assert client.is_superuser("ADMIN") is True
        assert client.authenticate("admin", "Password1!") is True
        assert client.authenticate("admin", "wrong-password") is False
        assert client.user_must_change_password("admin") is True

        with pytest.raises(ValueError, match="already exists"):
            client.create_user("admin", "Password1!")

        changed = client.change_password(
            "admin",
            "Password2!",
            requester="admin",
        )
        assert changed["password_changed"] is True
        assert client.authenticate("admin", "Password2!") is True
        assert client.user_must_change_password("admin") is False
        assert published
        assert client.current_version() > 0
    finally:
        con.close()


def test_non_superuser_cannot_change_another_password():
    Metadata.reset()
    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)
    service = CatalogService(
        DuckDBMetadataRepository(con),
        lambda: None,
        default_database="main",
    )
    client = CatalogClient(service)
    try:
        client.create_user("admin", "Password1!", is_superuser=True)
        client.create_user("alice", "Password1!")
        with pytest.raises(RewriteError, match="permission denied"):
            client.change_password(
                "admin",
                "Password2!",
                requester="alice",
            )
    finally:
        con.close()
