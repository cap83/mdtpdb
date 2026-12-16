import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from mdtpdb.storage.files import FileStore


def test_write_parquet_atomic_creates_table(tmp_path):
    path = tmp_path / "nested" / "part.parquet"
    table = pa.table({"id": [1, 2], "name": ["a", "b"]})

    result = FileStore.write_parquet_atomic(table, path)

    assert result == path
    assert pq.read_table(path).to_pylist() == table.to_pylist()
    assert list(path.parent.glob(".part.parquet.*.tmp")) == []


def test_write_parquet_atomic_replaces_existing_file(tmp_path):
    path = tmp_path / "part.parquet"
    FileStore.write_parquet_atomic(pa.table({"id": [1]}), path)
    FileStore.write_parquet_atomic(pa.table({"id": [2, 3]}), path)

    assert pq.read_table(path).to_pylist() == [{"id": 2}, {"id": 3}]


def test_write_parquet_atomic_cleans_temp_on_failure(tmp_path, monkeypatch):
    path = tmp_path / "part.parquet"

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(pq, "write_table", fail)

    with pytest.raises(OSError, match="disk full"):
        FileStore.write_parquet_atomic(pa.table({"id": [1]}), path)

    assert not path.exists()
    assert list(tmp_path.iterdir()) == []
