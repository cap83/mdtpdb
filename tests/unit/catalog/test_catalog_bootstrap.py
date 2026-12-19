import duckdb

from mdtpdb.catalog.api.client import CatalogClient
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.operations.service import CatalogService


def test_bootstrap_database_user_and_ownership_are_catalog_commits(workdir):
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
        result = client.bootstrap(
            database_name="main",
            database_path=str(workdir / "main"),
            explicit=False,
            user_name="admin",
            password="Password1!",
            must_change_password=False,
        )
        assert result["changed"] is True
        metadata = Metadata.get()
        database = metadata.get_database("main")
        assert database is not None
        assert "public" in database.schemas
        assert client.authenticate("admin", "Password1!") is True
        assert client.user_must_change_password("admin") is False
        user = metadata.users[0]
        assert database.owner_oid == user.oid
        assert database.schemas["public"].owner_oid == user.oid
        assert published
        assert client.current_version() == 1

        # A restart must not reset an existing account's password.
        second = client.bootstrap(
            database_name="main",
            database_path=str(workdir / "main"),
            explicit=False,
            user_name="admin",
            password="OtherPass2!",
            must_change_password=True,
        )
        assert second["changed"] is False
        assert client.authenticate("admin", "Password1!") is True
        assert client.authenticate("admin", "OtherPass2!") is False
    finally:
        con.close()
