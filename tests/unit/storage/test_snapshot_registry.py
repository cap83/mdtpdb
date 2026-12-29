from datetime import datetime, timedelta, timezone

from mdtpdb.server.components.snapshot import SnapshotReaper
from mdtpdb.storage.files.snapshot_registry import FolderSnapshotRegistry


def _source(tmp_path):
    source = tmp_path / "table"
    source.mkdir()
    (source / "part.parquet").write_bytes(b"data")
    return source


def test_snapshot_lifecycle_finish_delete_and_persistence(tmp_path):
    source = _source(tmp_path)
    registry_root = tmp_path / "registry"
    registry = FolderSnapshotRegistry(registry_root)
    target = tmp_path / "snapshot"

    record = registry.create(source, target, ttl_seconds=3600)
    assert record.state == "active"
    assert record.ttl_seconds == 3600
    assert record.expires_at is None
    assert registry_root.joinpath(
        f"{record.snapshot_id}.json"
    ).is_file()

    reopened = FolderSnapshotRegistry(registry_root)
    finished_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    finished = reopened.finish(record.snapshot_id, now=finished_at)
    assert finished.state == "finished"
    assert finished.expires_at == (
        finished_at + timedelta(seconds=3600)
    ).isoformat()

    assert reopened.delete(record.snapshot_id) is True
    assert not target.exists()
    assert source.joinpath("part.parquet").read_bytes() == b"data"
    assert reopened.list() == []
    assert reopened.delete(record.snapshot_id) is False


def test_snapshot_purge_only_removes_finished_expired(tmp_path):
    source = _source(tmp_path)
    registry = FolderSnapshotRegistry(tmp_path / "registry")
    expired = registry.create(
        source,
        tmp_path / "expired",
        ttl_seconds=10,
    )
    active = registry.create(
        source,
        tmp_path / "active",
        ttl_seconds=10,
    )
    kept = registry.create(
        source,
        tmp_path / "kept",
        ttl_seconds=3600,
    )
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    registry.finish(expired.snapshot_id, now=now)
    registry.finish(kept.snapshot_id, now=now)

    deleted = registry.purge_expired(
        now=now + timedelta(seconds=11)
    )

    assert deleted == [expired.snapshot_id]
    assert not expired.target.exists()
    assert active.target.exists()
    assert kept.target.exists()
    assert [record.snapshot_id for record in registry.list()] == [
        active.snapshot_id,
        kept.snapshot_id,
    ]


def test_snapshot_reaper_sweep_removes_expired(tmp_path):
    source = _source(tmp_path)
    registry = FolderSnapshotRegistry(tmp_path / "registry")
    record = registry.create(
        source,
        tmp_path / "snapshot",
        ttl_seconds=1,
    )
    registry.finish(
        record.snapshot_id,
        now=datetime(2020, 1, 1, tzinfo=timezone.utc),
    )

    deleted = SnapshotReaper(registry).sweep()

    assert deleted == [record.snapshot_id]
