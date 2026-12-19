import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from mdtpdb.catalog.api.commands import CreateDatabase
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.operations.service import CatalogService
from mdtpdb.storage.files.store import FileStore


def test_prepare_and_commit_ingest_writes_outside_catalog_lock(workdir):
    Metadata.reset()
    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)
    service = CatalogService(
        DuckDBMetadataRepository(con),
        lambda: None,
        default_database="main",
    )
    try:
        service.execute(
            CreateDatabase(
                name="main",
                location=str(workdir / "main"),
            )
        )
        data = pa.table({"id": [1, 2], "name": ["a", "b"]})
        prepared = service.prepare_ingest(
            ["events"],
            column_count=2,
            database_hint="main",
            mode="append",
        )
        assert prepared["partitioned"] is False
        FileStore.write_parquet_atomic(data, prepared["file_path"])

        committed = service.commit_ingest(
            prepared,
            rows=data.num_rows,
            column_count=2,
            mode="append",
        )
        assert committed["registered"] is True
        assert committed["rows"] == 2
        table = Metadata.get().get_table("main", "public", "events")
        assert table is not None
        assert table.files == [prepared["file"]]
        assert pq.read_table(prepared["file_path"]).to_pylist() == [
            {"id": 1, "name": "a"},
            {"id": 2, "name": "b"},
        ]

        prepared = service.prepare_ingest(
            ["events"],
            column_count=2,
            database_hint="main",
            mode="append",
            operation_id="op-1",
        )
        FileStore.write_parquet_atomic(data, prepared["file_path"])
        committed = service.commit_ingest(
            prepared,
            rows=data.num_rows,
            column_count=2,
            mode="append",
            operation_id="op-1",
        )
        assert committed["registered"] is False
        assert len(table.files) == 2

        replay = service.commit_ingest(
            prepared,
            rows=data.num_rows,
            column_count=2,
            mode="append",
            operation_id="op-1",
        )
        assert replay["already_applied"] is True
        assert len(table.files) == 2
    finally:
        con.close()
