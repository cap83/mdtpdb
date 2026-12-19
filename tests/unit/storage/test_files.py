import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from mdtpdb.storage.files import store as files_module
from mdtpdb.storage.files.store import FileStore, fsync_directory


def test_write_parquet_atomic_creates_table(tmp_path):
    path = tmp_path / "nested" / "part.parquet"
    table = pa.table({"id": [1, 2], "name": ["a", "b"]})

    result = FileStore.write_parquet_atomic(table, path)

    assert result == path
    assert pq.read_table(path).to_pylist() == table.to_pylist()
    assert list(path.parent.glob(".part.parquet.*.tmp")) == []


@pytest.mark.parametrize(
    ("policy", "expected"),
    [("snappy", "SNAPPY"), ("zstd", "ZSTD"), ("none", "UNCOMPRESSED")],
)
def test_write_parquet_atomic_uses_compression_policy(
    tmp_path,
    policy,
    expected,
):
    path = tmp_path / f"{policy}.parquet"
    FileStore.write_parquet_atomic(
        pa.table({"id": [1, 2]}),
        path,
        compression=policy,
    )
    metadata = pq.read_metadata(path)
    assert metadata.row_group(0).column(0).compression == expected


def test_write_parquet_atomic_replaces_existing_file(tmp_path):
    path = tmp_path / "part.parquet"
    FileStore.write_parquet_atomic(pa.table({"id": [1]}), path)
    FileStore.write_parquet_atomic(pa.table({"id": [2, 3]}), path)

    assert pq.read_table(path).to_pylist() == [{"id": 2}, {"id": 3}]


def test_write_parquet_atomic_fsyncs_before_rename(tmp_path, monkeypatch):
    calls = []
    real_fsync = files_module.os.fsync

    def recording_fsync(fd):
        calls.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(files_module.os, "fsync", recording_fsync)
    path = tmp_path / "part.parquet"

    FileStore.write_parquet_atomic(pa.table({"id": [1]}), path)

    # One file fsync always; POSIX also fsyncs the parent directory.
    assert calls
    assert pq.read_table(path).to_pylist() == [{"id": 1}]


@pytest.mark.skipif(files_module.os.name == "nt", reason="directory fsync is POSIX-only")
def test_fsync_directory_accepts_existing_directory(tmp_path):
    fsync_directory(tmp_path)


def test_write_parquet_atomic_cleans_temp_on_failure(tmp_path, monkeypatch):
    path = tmp_path / "part.parquet"

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(pq, "write_table", fail)

    with pytest.raises(OSError, match="disk full"):
        FileStore.write_parquet_atomic(pa.table({"id": [1]}), path)

    assert not path.exists()
    assert list(tmp_path.iterdir()) == []
