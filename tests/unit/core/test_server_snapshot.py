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


def test_snapshot_pauses_dml_and_registers_lifecycle(tmp_path, monkeypatch):
    source = tmp_path / "table"
    source.mkdir()
    (source / "part.parquet").write_bytes(b"data")
    queue = _DmlQueueStub()
    registry = FolderSnapshotRegistry(tmp_path / "registry")
    server = _Server(queue, registry)
    original = registry_module.snapshot_folder

    def checked_snapshot(folder, target):
        assert queue.paused is True
        return original(folder, target)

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
