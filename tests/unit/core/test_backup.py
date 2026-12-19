from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa

from mdtpdb.storage.backup import (
    backup_manifest_issues,
    backup_manifest_table,
    build_backup_manifest,
)
from mdtpdb.system_views.sessions import execute_system_query, is_backup_query


def test_backup_manifest_catalog_managed_and_external(tmp_path):
    catalog = tmp_path / "system.db"
    catalog.write_bytes(b"catalog")
    wal = tmp_path / "system.db.wal"
    wal.write_bytes(b"wal")
    dml_wal = tmp_path / "dml.wal"
    dml_wal.write_bytes(b"dml")

    managed = tmp_path / "orders"
    managed.mkdir()
    part = managed / "part-a.parquet"
    part.write_bytes(b"parquet")

    external_dir = tmp_path / "external"
    external_dir.mkdir()

    managed_table = SimpleNamespace(
        name="orders",
        location=str(managed),
        files=["part-a.parquet"],
    )
    external_table = SimpleNamespace(
        name="events",
        location=str(external_dir),
        files=[],
    )
    s3_table = SimpleNamespace(
        name="taxi",
        location="s3://bucket/prefix",
        files=[],
    )
    schema = SimpleNamespace(
        name="public",
        tables={
            "orders": managed_table,
            "events": external_table,
            "taxi": s3_table,
        },
    )
    database = SimpleNamespace(
        name="db",
        location=str(tmp_path),
        schemas={"public": schema},
    )
    metadata = SimpleNamespace(databases={"db": database})

    rows = build_backup_manifest(str(catalog), metadata, 5)
    by_kind = {row["kind"]: row for row in rows}

    assert by_kind["catalog"]["path"] == str(catalog.resolve())
    assert by_kind["catalog"]["size_bytes"] == len(b"catalog")
    assert by_kind["catalog_wal"]["path"] == str(wal.resolve())
    assert by_kind["dml_wal"]["path"] == str(dml_wal.resolve())
    assert by_kind["managed_file"]["path"] == str(part)
    assert by_kind["managed_file"]["size_bytes"] == len(b"parquet")
    assert by_kind["managed_file"]["snapshot_version"] == 5
    external = next(row for row in rows if row["table_name"] == "events")
    assert external["external"] is True
    assert external["file_exists"] is None

    s3 = next(row for row in rows if row["table_name"] == "taxi")
    assert s3["path"] == "s3://bucket/prefix"
    assert s3["external"] is True


def test_backup_manifest_includes_partition_files_and_reports_missing(tmp_path):
    base = tmp_path / "partitioned"
    folder = base / "partitions" / "p1"
    folder.mkdir(parents=True)
    (folder / "part-a.parquet").write_bytes(b"a")
    partition = SimpleNamespace(
        name="p1",
        directory="partitions/p1",
        files=["part-a.parquet", "missing.parquet"],
    )
    table = SimpleNamespace(
        name="events",
        location=str(base),
        files=[],
        partition_strategy="range",
        partitions=[partition],
    )
    schema = SimpleNamespace(name="public", tables={"events": table})
    database = SimpleNamespace(
        name="db",
        location=str(tmp_path),
        schemas={"public": schema},
    )

    rows = build_backup_manifest(
        str(tmp_path / "system.db"),
        SimpleNamespace(databases={"db": database}),
        9,
    )
    managed = [row for row in rows if row["kind"] == "managed_file"]
    assert {Path(row["path"]).name for row in managed} == {
        "part-a.parquet",
        "missing.parquet",
    }
    issues = backup_manifest_issues(rows, expected_version=9)
    assert any("missing.parquet" in issue for issue in issues)
    assert backup_manifest_issues(rows, expected_version=10)


def test_backup_manifest_table_has_stable_columns(tmp_path):
    rows = build_backup_manifest(
        str(tmp_path / "system.db"),
        SimpleNamespace(databases={}),
        1,
    )
    table = backup_manifest_table(rows)

    assert isinstance(table, pa.Table)
    assert "kind" in table.column_names
    assert "snapshot_version" in table.column_names


def test_backup_manifest_system_table():
    assert is_backup_query("select * from mdp.backup_manifest")
    assert is_backup_query("select path from mdp.backup_manifest where kind='catalog'")
    assert not is_backup_query("select * from mdp.sessions")

    rows = [
        {
            "kind": "catalog",
            "database": None,
            "schema_name": None,
            "table_name": None,
            "path": "/data/system.db",
            "folder": "/data",
            "size_bytes": 10,
            "external": False,
            "file_exists": True,
            "snapshot_version": 1,
        }
    ]
    table = execute_system_query(
        "select kind, path, size_bytes from mdp.backup_manifest",
        [],
        [],
        [],
        rows,
    )

    assert table.to_pylist() == [
        {"kind": "catalog", "path": "/data/system.db", "size_bytes": 10}
    ]
