"""Durable idempotency requests for Flight ingest and CTAS."""

from __future__ import annotations

import duckdb
import pyarrow as pa
import pytest

from mdtpdb.catalog.api.commands import CreateDatabase, parse_create_table_as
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


def test_request_claim_and_committed_replay():
    service, connection = _service()
    try:
        assert service.find_request("req-1") is None
        assert service.claim_request("req-1", "flight_ingest") is None
        assert service.find_request("req-1") is None
        with pytest.raises(CatalogError, match="in progress"):
            service.claim_request("req-1", "flight_ingest")

        service.record_request("req-1", "flight_ingest", {"rows": 3})
        assert service.find_request("req-1") == {"rows": 3}
        assert service.claim_request("req-1", "flight_ingest") == {"rows": 3}

        service.release_request("req-1")
        assert service.find_request("req-1") == {"rows": 3}
    finally:
        connection.close()


def test_releasing_an_unfinished_request_allows_retry():
    service, connection = _service()
    try:
        assert service.claim_request("req-2", "ctas") is None
        service.release_request("req-2")
        assert service.claim_request("req-2", "ctas") is None
    finally:
        connection.close()


def test_startup_clear_releases_unfinished_requests():
    service, connection = _service()
    try:
        assert service.claim_request("req-3", "ctas") is None
        assert service.repository.clear_in_progress_requests() == 1
        assert service.claim_request("req-3", "ctas") is None
    finally:
        connection.close()


def test_prepare_rejects_replayed_operation_file(workdir):
    service, connection = _service()
    try:
        service.execute(
            CreateDatabase(
                name="db1",
                location=str(workdir / "db1"),
            )
        )
        service.ingest(
            ["events"],
            pa.table({"id": [1]}),
            operation_id="tok-1",
        )
        with pytest.raises(CatalogError, match="already applied"):
            service.prepare_ingest(
                ["events"],
                column_count=1,
                operation_id="tok-1",
                reject_applied=True,
            )
    finally:
        connection.close()


def test_dml_replay_can_reuse_operation_file_for_manifest_check(workdir):
    service, connection = _service()
    try:
        service.execute(
            CreateDatabase(
                name="db1",
                location=str(workdir / "db1"),
            )
        )
        service.ingest(
            ["events"],
            pa.table({"id": [1]}),
            operation_id="tok-dml",
        )
        prepared = service.prepare_ingest(
            ["events"],
            column_count=1,
            operation_id="tok-dml",
        )
        assert prepared["file"] == "dml-tok-dml.parquet"
    finally:
        connection.close()


def test_ctas_parser_extracts_request_id_hint():
    command = parse_create_table_as(
        "/* mdtpdb_request_id=ctas-1 */ "
        "CREATE TABLE analytics.public.persisted AS SELECT 1 AS id"
    )

    assert command is not None
    assert command.request_id == "ctas-1"
    assert "mdtpdb_request_id" not in command.select_sql
