"""Catalog durability: every committed catalog change is checkpointed."""

from __future__ import annotations

from pathlib import Path

import duckdb

import pytest

from mdtpdb.catalog.api.commands import CreateDatabase
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import Metadata, MetadataObject
from mdtpdb.catalog.operations.service import CatalogError, CatalogService


def test_catalog_commit_checkpoints_and_reopens(workdir):
    Metadata.reset()
    database_path = workdir / "system.db"
    connection = duckdb.connect(str(database_path))
    DuckDBMetadataRepository.ensure_catalog_db(connection)
    service = CatalogService(
        DuckDBMetadataRepository(connection),
        lambda: None,
    )
    try:
        service.execute(
            CreateDatabase(
                name="demo",
                location=str(workdir / "data" / "demo"),
            )
        )
        assert not Path(f"{database_path}.wal").exists()
    finally:
        connection.close()

    reopened = duckdb.connect(str(database_path), read_only=True)
    try:
        assert reopened.execute(
            "select count(*) from catalog_database where name = 'demo'"
        ).fetchone()[0] == 1
    finally:
        reopened.close()


def _memory_service():
    Metadata.reset()
    connection = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(connection)
    service = CatalogService(
        DuckDBMetadataRepository(connection),
        lambda: None,
    )
    return service, connection


def test_failed_commit_reloads_metadata_and_clears_dirty_state(
    workdir,
    monkeypatch,
):
    service, connection = _memory_service()
    original_save = service.repository.save_changes

    def fail_save(*args, **kwargs):
        raise RuntimeError("catalog commit failed")

    monkeypatch.setattr(service.repository, "save_changes", fail_save)
    try:
        with pytest.raises(RuntimeError, match="catalog commit failed"):
            service.execute(
                CreateDatabase(
                    name="bad",
                    location=str(workdir / "bad"),
                )
            )
        assert Metadata.get().get_database("bad") is None
        changed, deleted = MetadataObject.catalog.changes()
        assert not changed and not deleted
        assert service.degraded_reason is None

        monkeypatch.setattr(
            service.repository,
            "save_changes",
            original_save,
        )
        service.execute(
            CreateDatabase(
                name="good",
                location=str(workdir / "good"),
            )
        )
        assert Metadata.get().get_database("good") is not None
    finally:
        connection.close()


def test_failed_reload_degrades_catalog_until_restart(
    workdir,
    monkeypatch,
):
    service, connection = _memory_service()

    def fail_save(*args, **kwargs):
        raise RuntimeError("catalog commit failed")

    def fail_load(*args, **kwargs):
        raise RuntimeError("catalog reload failed")

    monkeypatch.setattr(service.repository, "save_changes", fail_save)
    monkeypatch.setattr(service.repository, "load", fail_load)
    try:
        with pytest.raises(RuntimeError, match="catalog commit failed"):
            service.execute(
                CreateDatabase(
                    name="bad",
                    location=str(workdir / "bad"),
                )
            )
        assert service.degraded_reason
        with pytest.raises(CatalogError, match="degraded"):
            service.execute(
                CreateDatabase(
                    name="next",
                    location=str(workdir / "next"),
                )
            )
    finally:
        connection.close()


def test_publish_failure_does_not_rollback_committed_metadata(
    workdir,
    monkeypatch,
):
    service, connection = _memory_service()

    def fail_publish():
        raise RuntimeError("metadata publication failed")

    monkeypatch.setattr(service, "publish", fail_publish)
    try:
        with pytest.raises(RuntimeError, match="metadata publication failed"):
            service.execute(
                CreateDatabase(
                    name="kept",
                    location=str(workdir / "kept"),
                )
            )
        assert Metadata.get().get_database("kept") is not None
        assert service.degraded_reason is None
        assert connection.execute(
            "select count(*) from catalog_database where name = 'kept'"
        ).fetchone()[0] == 1
    finally:
        connection.close()
