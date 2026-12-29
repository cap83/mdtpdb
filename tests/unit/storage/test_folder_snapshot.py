import os

import pytest

from mdtpdb.storage.files import folder_snapshot as snapshot_module
from mdtpdb.storage.files.folder_snapshot import (
    FolderSnapshotError,
    snapshot_folder,
)


def test_snapshot_folder_hardlinks_tree(tmp_path):
    source = tmp_path / "table"
    (source / "nested").mkdir(parents=True)
    (source / "empty").mkdir()
    (source / "part-1.parquet").write_bytes(b"one")
    (source / "nested" / "part-2.parquet").write_bytes(b"two-two")
    target = tmp_path / "table.snapshot"

    result = snapshot_folder(source, target)

    assert result.source == source.resolve()
    assert result.target == target.resolve()
    assert result.files == 2
    assert result.directories == 2
    assert result.size_bytes == 10
    assert result.mode == "hardlink"
    assert (target / "empty").is_dir()
    assert os.path.samefile(
        source / "part-1.parquet",
        target / "part-1.parquet",
    )
    assert os.path.samefile(
        source / "nested" / "part-2.parquet",
        target / "nested" / "part-2.parquet",
    )


def test_snapshot_freezes_file_set_but_not_in_place_content(tmp_path):
    source = tmp_path / "table"
    source.mkdir()
    first = source / "first.parquet"
    first.write_bytes(b"v1")
    snapshot_folder(source, tmp_path / "snapshot")

    first.unlink()
    (source / "new.parquet").write_bytes(b"new")

    assert (tmp_path / "snapshot" / "first.parquet").read_bytes() == b"v1"
    assert not (tmp_path / "snapshot" / "new.parquet").exists()

    # The shared inode intentionally means an in-place write is visible in
    # both trees; managed Parquet files are never modified in place.
    (source / "second.parquet").write_bytes(b"v1")
    snapshot_folder(source, tmp_path / "snapshot-in-place")
    (source / "second.parquet").write_bytes(b"v2")
    assert (
        tmp_path / "snapshot-in-place" / "second.parquet"
    ).read_bytes() == b"v2"


def test_snapshot_can_skip_hidden_staging_entries(tmp_path):
    source = tmp_path / "table"
    (source / ".ingest-staging").mkdir(parents=True)
    (source / "part.parquet").write_bytes(b"data")
    (source / ".ingest-staging" / "tmp.parquet").write_bytes(b"tmp")

    result = snapshot_folder(
        source,
        tmp_path / "snapshot",
        skip_hidden=True,
    )

    assert result.files == 1
    assert (tmp_path / "snapshot" / "part.parquet").is_file()
    assert not (tmp_path / "snapshot" / ".ingest-staging").exists()


def test_snapshot_default_target_is_a_sibling(tmp_path):
    source = tmp_path / "table"
    source.mkdir()
    (source / "part.parquet").write_bytes(b"data")

    result = snapshot_folder(source)

    assert result.target.parent == source.parent
    assert result.target.name.startswith("table.snapshot-")
    assert result.target.is_dir()


def test_snapshot_rejects_existing_or_nested_targets(tmp_path):
    source = tmp_path / "table"
    source.mkdir()
    existing = tmp_path / "existing"
    existing.mkdir()

    with pytest.raises(FolderSnapshotError, match="already exists"):
        snapshot_folder(source, existing)

    with pytest.raises(FolderSnapshotError, match="inside the source"):
        snapshot_folder(source, source / "nested")


def test_snapshot_rejects_missing_source(tmp_path):
    with pytest.raises(FolderSnapshotError, match="does not exist"):
        snapshot_folder(tmp_path / "missing", tmp_path / "snapshot")


def test_snapshot_cleans_temp_on_hardlink_failure(tmp_path, monkeypatch):
    source = tmp_path / "table"
    source.mkdir()
    (source / "part.parquet").write_bytes(b"data")
    target = tmp_path / "snapshot"

    def fail_link(*args, **kwargs):
        raise OSError("hardlinks are unavailable")

    monkeypatch.setattr(snapshot_module.os, "link", fail_link)

    with pytest.raises(FolderSnapshotError, match="hardlink"):
        snapshot_folder(source, target)

    assert not target.exists()
    assert not list(tmp_path.glob(".snapshot.*.tmp"))


def test_snapshot_rejects_symlinks(tmp_path):
    source = tmp_path / "table"
    source.mkdir()
    (source / "part.parquet").write_bytes(b"data")
    try:
        (source / "link.parquet").symlink_to(source / "part.parquet")
    except OSError as exc:
        pytest.skip(f"cannot create a symlink on this platform: {exc}")

    with pytest.raises(FolderSnapshotError, match="symlinks"):
        snapshot_folder(source, tmp_path / "snapshot")
