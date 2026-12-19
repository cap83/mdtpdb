"""Reader leases pin manifest files across concurrent DML/DDL cleanup."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pyarrow as pa
import pytest

from mdtpdb.catalog.api.commands import CreateDatabase, CreateSchema, Drop
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.operations.service import CatalogError, CatalogService


def _service():
    Metadata.reset()
    connection = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(connection)
    service = CatalogService(
        DuckDBMetadataRepository(connection),
        lambda: None,
    )
    return service, connection


def test_reader_lease_pins_versions_until_release(workdir):
    service, connection = _service()
    try:
        service.execute(
            CreateDatabase(
                name="db1",
                location=str(workdir / "db1"),
            )
        )
        lease = service.acquire_reader_lease(owner="reader-1")
        service.execute(CreateSchema(name="s1"))

        assert service.has_active_readers_below(
            service.repository.current_version()
        )
        assert service.can_delete_data() is False

        assert service.release_reader_lease(lease["token"]) is True
        assert service.can_delete_data() is True
    finally:
        connection.close()


def test_drop_table_retains_files_while_reader_is_active(workdir):
    service, connection = _service()
    try:
        service.execute(
            CreateDatabase(
                name="db1",
                location=str(workdir / "db1"),
            )
        )
        service.ingest(["events"], pa.table({"id": [1]}))
        table = Metadata.get().get_table("db1", "public", "events")
        folder = Path(table.location)
        files = list(folder.glob("*.parquet"))
        assert files

        lease = service.acquire_reader_lease(owner="reader-1")
        with pytest.raises(CatalogError, match="active readers"):
            service.execute(Drop(parts=["events"], kind="table"))
        assert all(path.exists() for path in files)
        assert Metadata.get().get_table("db1", "public", "events") is not None

        service.release_reader_lease(lease["token"])
        service.execute(Drop(parts=["events"], kind="table"))
        assert not folder.exists()
    finally:
        connection.close()
