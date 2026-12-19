import duckdb
import pytest

from mdtpdb.storage.files.folder_parquet import (
    ParquetFolderError,
    describe_parquet,
    load_parquet_metadata,
)


def make_parquet(workdir, name: str = "orders"):
    folder = workdir / name
    folder.mkdir()

    con = duckdb.connect(":memory:")
    con.execute(
        "copy (select 1 as id, 'a' as name) to ? (format parquet)",
        [str(folder / "part-0.parquet")],
    )
    con.close()

    return folder


def test_describe_parquet(workdir):
    folder = make_parquet(workdir)
    con = duckdb.connect(":memory:")

    columns = describe_parquet(con, folder)

    assert [column["name"] for column in columns] == ["id", "name"]
    assert columns[0]["data_type"] == "INTEGER"
    assert columns[1]["data_type"] == "VARCHAR"


def test_empty_folder_is_an_error(workdir):
    folder = workdir / "empty"
    folder.mkdir()
    con = duckdb.connect(":memory:")

    with pytest.raises(ParquetFolderError):
        describe_parquet(con, folder)


def test_missing_folder_is_an_error(workdir):
    con = duckdb.connect(":memory:")

    with pytest.raises(ParquetFolderError):
        describe_parquet(con, workdir / "missing")


def test_load_parquet_metadata(workdir):
    folder = make_parquet(workdir)
    con = duckdb.connect(":memory:")

    columns = load_parquet_metadata(con, folder)

    assert [column.name for column in columns] == ["id", "name"]
    assert [column.ordinal for column in columns] == [0, 1]
    assert columns[0].table_id == -1
