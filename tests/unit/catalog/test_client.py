import duckdb

from mdtpdb.catalog.api.client import CatalogClient
from mdtpdb.catalog.api.commands import CreateDatabase
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import Metadata, MetadataObject
from mdtpdb.catalog.operations.service import CatalogService


def test_client_executes_typed_command_and_exposes_control_reads(workdir):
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
        client.execute(
            CreateDatabase(
                name="analytics",
                location=str(workdir / "analytics"),
            )
        )

        assert Metadata.get().get_database("analytics") is not None
        assert published
        assert client.current_version() == 1
        assert [version for version, _ in client.change_log_after(0)] == [1]
        assert client.table_exists(["analytics", "public", "missing"]) is False
        assert client.lock_snapshot()["owner"] is None
        with client.write_lock():
            assert client.lock_snapshot()["owner"] is not None
    finally:
        MetadataObject.catalog.clear_changes()
        con.close()
