import pytest

from mdtpdb.server.components import snapshot as snapshot_component
from mdtpdb.server.components.snapshot import ServerSnapshotMixin
from mdtpdb.storage.files.folder_snapshot import FolderSnapshotError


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
    def __init__(self, queue) -> None:
        self.dml_queue = queue


def test_snapshot_pauses_dml_until_active_jobs_finish(tmp_path, monkeypatch):
    source = tmp_path / "table"
    source.mkdir()
    (source / "part.parquet").write_bytes(b"data")
    queue = _DmlQueueStub()
    server = _Server(queue)
    original = snapshot_component._snapshot_folder

    def checked_snapshot(folder, target):
        assert queue.paused is True
        return original(folder, target)

    monkeypatch.setattr(snapshot_component, "_snapshot_folder", checked_snapshot)

    result = server.snapshot_folder(str(source), str(tmp_path / "snapshot"), timeout=7)

    assert result["files"] == 1
    assert (tmp_path / "snapshot" / "part.parquet").is_file()
    assert queue.calls == [("pause", 7), "resume"]
    assert queue.paused is False


def test_snapshot_resumes_dml_when_snapshot_fails(tmp_path):
    queue = _DmlQueueStub()
    server = _Server(queue)

    with pytest.raises(FolderSnapshotError):
        server.snapshot_folder(str(tmp_path / "missing"), str(tmp_path / "snapshot"))

    assert queue.calls == [("pause", None), "resume"]
    assert queue.paused is False
