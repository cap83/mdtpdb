from pathlib import Path

import pytest

from mdtpdb.server.components.snapshot import ServerSnapshotMixin
from mdtpdb.storage.files import snapshot_registry as registry_module
from mdtpdb.storage.files.folder_snapshot import FolderSnapshotError
from mdtpdb.storage.files.snapshot_registry import FolderSnapshotRegistry


class _DmlQueueStub:
    def __init__(self) -> None:
        self.paused = False
        self.calls = []

    def pause(self, timeout=None) -> None:
        self.calls.append(("pause", timeout))
        self.paused = True

    def resume(self) -> None:
        self.calls.append("resume")
        self.paused = False


class _Server(ServerSnapshotMixin):
    def __init__(self, queue, registry) -> None:
        self.dml_queue = queue
        self.snapshot_registry = registry
        self.read_only = False

    def assert_writable(self, action="writes"):
        if self.read_only:
            raise RuntimeError(f"read-only: {action}")


def test_snapshot_pauses_dml_and_registers_lifecycle(tmp_path, monkeypatch):
    source = tmp_path / "table"
    source.mkdir()
    (source / "part.parquet").write_bytes(b"data")
    queue = _DmlQueueStub()
    registry = FolderSnapshotRegistry(tmp_path / "registry")
    server = _Server(queue, registry)
    original = registry_module.snapshot_folder

    def checked_snapshot(folder, target, *, skip_hidden=False):
        assert queue.paused is True
        return original(folder, target, skip_hidden=skip_hidden)

    monkeypatch.setattr(registry_module, "snapshot_folder", checked_snapshot)

    result = server.snapshot_folder(
        str(source),
        str(tmp_path / "snapshot"),
        ttl_seconds=60,
        timeout=7,
    )

    assert result["files"] == 1
    assert result["state"] == "active"
    assert result["ttl_seconds"] == 60
    assert (tmp_path / "snapshot" / "part.parquet").is_file()
    assert queue.calls == [("pause", 7), "resume"]
    assert queue.paused is False

    finished = server.finish_snapshot(result["snapshot_id"])
    assert finished["state"] == "finished"
    assert finished["expires_at"] is not None

    deleted = server.delete_snapshot(result["snapshot_id"])
    assert deleted["deleted"] is True
    assert not (tmp_path / "snapshot").exists()
    assert source.joinpath("part.parquet").read_bytes() == b"data"


def test_snapshot_resumes_dml_when_snapshot_fails(tmp_path):
    queue = _DmlQueueStub()
    registry = FolderSnapshotRegistry(tmp_path / "registry")
    server = _Server(queue, registry)

    with pytest.raises(FolderSnapshotError):
        server.snapshot_folder(
            str(tmp_path / "missing"),
            str(tmp_path / "snapshot"),
        )

    assert queue.calls == [("pause", None), "resume"]
    assert queue.paused is False


def test_begin_backup_metadata_and_managed_roots(tmp_path):
    from types import SimpleNamespace

    from mdtpdb.storage.files.folder_snapshot import FolderSnapshotError

    database = tmp_path / "db"
    (database / ".ingest-staging").mkdir(parents=True)
    (database / "part.parquet").write_bytes(b"db")
    (database / ".ingest-staging" / "tmp.parquet").write_bytes(b"tmp")

    custom_table = tmp_path / "custom-table"
    custom_table.mkdir()
    (custom_table / "part.parquet").write_bytes(b"custom")

    external = tmp_path / "external"
    external.mkdir()
    (external / "part.parquet").write_bytes(b"external")

    metadata = SimpleNamespace(
        databases={
            "main": SimpleNamespace(
                location=str(database),
                schemas={
                    "public": SimpleNamespace(
                        tables={
                            "custom": SimpleNamespace(
                                location=str(custom_table),
                                files=["part.parquet"],
                                partition_strategy=None,
                            ),
                            "external": SimpleNamespace(
                                location=str(external),
                                files=[],
                                partition_strategy=None,
                            ),
                        }
                    )
                },
            )
        }
    )
    queue = _DmlQueueStub()
    registry = FolderSnapshotRegistry(tmp_path / "registry")
    catalog = _CatalogStub()
    server = _BackupServer(queue, registry, metadata, catalog)
    metadata_path = tmp_path / "metadata.duckdb"

    backup = server.begin_backup(
        str(metadata_path),
        ttl_seconds=600,
        timeout=7,
    )

    assert backup["catalog_version"] == 42
    assert metadata_path.is_file()
    assert Path(backup["restore_manifest_path"]).is_file()
    assert queue.calls == [("pause", 7), "resume"]
    assert catalog.acquired == 1
    assert catalog.released == 1
    sources = {item["source"] for item in backup["snapshots"]}
    assert sources == {str(database), str(custom_table)}
    assert all(item["state"] == "active" for item in backup["snapshots"])
    assert all(item["ttl_seconds"] == 600 for item in backup["snapshots"])

    db_snapshot = next(
        item for item in backup["snapshots"]
        if item["source"] == str(database)
    )
    assert (Path(db_snapshot["target"]) / "part.parquet").is_file()
    assert not (Path(db_snapshot["target"]) / ".ingest-staging").exists()

    for snapshot_id in backup["snapshot_ids"]:
        server.finish_snapshot(snapshot_id)
        server.delete_snapshot(snapshot_id)
    assert registry.list() == []


def test_begin_backup_rolls_back_created_snapshots_and_metadata(tmp_path):
    from types import SimpleNamespace

    good = tmp_path / "a-good"
    good.mkdir()
    (good / "part.parquet").write_bytes(b"good")
    missing = tmp_path / "z-missing"
    metadata = SimpleNamespace(
        databases={
            "good": SimpleNamespace(location=str(good), schemas={}),
            "missing": SimpleNamespace(location=str(missing), schemas={}),
        }
    )
    queue = _DmlQueueStub()
    registry = FolderSnapshotRegistry(tmp_path / "registry")
    catalog = _CatalogStub()
    server = _BackupServer(queue, registry, metadata, catalog)
    metadata_path = tmp_path / "metadata.duckdb"

    with pytest.raises(FolderSnapshotError):
        server.begin_backup(str(metadata_path), timeout=5)

    assert not metadata_path.exists()
    assert registry.list() == []
    assert queue.calls == [("pause", 5), "resume"]
    assert catalog.acquired == 1
    assert catalog.released == 1


def test_begin_backup_can_select_one_database(tmp_path):
    from types import SimpleNamespace

    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_root.mkdir()
    second_root.mkdir()
    (first_root / "part.parquet").write_bytes(b"first")
    (second_root / "part.parquet").write_bytes(b"second")
    metadata = SimpleNamespace(
        databases={
            "first": SimpleNamespace(
                name="first",
                location=str(first_root),
                schemas={},
            ),
            "second": SimpleNamespace(
                name="second",
                location=str(second_root),
                schemas={},
            ),
        }
    )
    queue = _DmlQueueStub()
    registry = FolderSnapshotRegistry(tmp_path / "registry")
    catalog = _CatalogStub()
    server = _BackupServer(queue, registry, metadata, catalog)

    backup = server.begin_backup(
        str(tmp_path / "metadata.duckdb"),
        database="first",
    )

    assert backup["database"] == "first"
    assert server.last_backup_database == "first"
    assert [item["source"] for item in backup["snapshots"]] == [
        str(first_root)
    ]
    assert queue.calls == [("pause", None), "resume"]
    assert catalog.acquired == 1
    assert catalog.released == 1


class _CatalogStub:
    def __init__(self) -> None:
        self.acquired = 0
        self.released = 0

    def acquire_reader_lease(self, *, owner=None, version=None):
        self.acquired += 1
        return {"token": "lease-1", "version": 42}

    def release_reader_lease(self, token):
        assert token == "lease-1"
        self.released += 1
        return True


class _BackupServer(ServerSnapshotMixin):
    def __init__(self, queue, registry, metadata, catalog) -> None:
        self.dml_queue = queue
        self.snapshot_registry = registry
        self.metadata = metadata
        self.catalog = catalog
        self.read_only = False
        self.last_backup_database = None

    def assert_writable(self, action="writes"):
        if self.read_only:
            raise RuntimeError(f"read-only: {action}")

    def backup_metadata(self, path, user=None, database=None):
        self.last_backup_database = database
        target = Path(path)
        target.write_bytes(b"metadata")
        return {
            "path": str(target),
            "size_bytes": target.stat().st_size,
            "snapshot_version": 42,
            "database": database,
        }
