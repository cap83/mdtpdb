import json

import duckdb
import pytest

from mdtpdb.restore_backup import (
    RESTORE_MANIFEST_FORMAT,
    RestoreError,
    parse_path_mappings,
    restore_backup,
)


def _metadata_backup(path, *, cwd, database_root, external):
    connection = duckdb.connect(str(path))
    try:
        connection.execute(
            "CREATE TABLE catalog_database (id BIGINT, location VARCHAR)"
        )
        connection.execute(
            "CREATE TABLE catalog_table (id BIGINT, location VARCHAR)"
        )
        connection.execute(
            "CREATE TABLE catalog_move (operation_id VARCHAR)"
        )
        connection.execute(
            "INSERT INTO catalog_database VALUES (1, ?)",
            ["data/main"],
        )
        connection.execute(
            "INSERT INTO catalog_table VALUES (1, ?)",
            [str(database_root / "public" / "orders")],
        )
        connection.execute(
            "INSERT INTO catalog_table VALUES (2, ?)",
            [str(external)],
        )
        connection.execute(
            "INSERT INTO catalog_table VALUES (3, NULL)"
        )
    finally:
        connection.close()
    return path


def test_restore_copies_snapshot_and_rewrites_metadata_paths(tmp_path):
    old_cwd = tmp_path / "old"
    old_cwd.mkdir()
    old_root = old_cwd / "data" / "main"
    old_root.mkdir(parents=True)
    (old_root / "part.parquet").write_bytes(b"data")
    external = tmp_path / "external"
    external.mkdir()

    metadata_backup = _metadata_backup(
        tmp_path / "metadata.duckdb",
        cwd=old_cwd,
        database_root=old_root,
        external=external,
    )
    snapshot = tmp_path / "main.snapshot"
    snapshot.mkdir()
    (snapshot / "part.parquet").write_bytes(b"data")
    manifest_path = tmp_path / "metadata.duckdb.restore.json"
    manifest_path.write_text(
        json.dumps(
            {
                "format": RESTORE_MANIFEST_FORMAT,
                "metadata_path": str(metadata_backup),
                "cwd": str(old_cwd),
                "snapshots": [
                    {
                        "source": str(old_root),
                        "snapshot": str(snapshot),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    new_root = tmp_path / "new" / "main"
    metadata_out = tmp_path / "restored" / "system.db"

    result = restore_backup(
        manifest_path,
        {old_root: new_root},
        metadata_out,
    )

    assert result["snapshots"][0]["copied"] is True
    assert (new_root / "part.parquet").read_bytes() == b"data"
    assert snapshot.joinpath("part.parquet").read_bytes() == b"data"

    connection = duckdb.connect(str(metadata_out), read_only=True)
    try:
        assert connection.execute(
            "SELECT location FROM catalog_database"
        ).fetchone()[0] == str(new_root)
        rows = connection.execute(
            "SELECT id, location FROM catalog_table ORDER BY id"
        ).fetchall()
        assert rows == [
            (1, str(new_root / "public" / "orders")),
            (2, str(external)),
            (3, None),
        ]
    finally:
        connection.close()
    assert result["metadata"]["database_paths_changed"] == 1
    assert result["metadata"]["table_paths_changed"] == 1
    assert str(external) in result["metadata"]["unmapped_table_locations"]

    original = duckdb.connect(str(metadata_backup), read_only=True)
    try:
        assert original.execute(
            "SELECT location FROM catalog_database"
        ).fetchone()[0] == "data/main"
    finally:
        original.close()


def test_restore_uses_source_aliases_and_metadata_override(tmp_path):
    old_root = tmp_path / "old" / "data" / "main"
    old_root.mkdir(parents=True)
    external = tmp_path / "external"
    external.mkdir()
    metadata_backup = _metadata_backup(
        tmp_path / "metadata.duckdb",
        cwd=tmp_path,
        database_root=old_root,
        external=external,
    )
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    manifest = tmp_path / "restore.json"
    manifest.write_text(
        json.dumps(
            {
                "format": RESTORE_MANIFEST_FORMAT,
                "metadata_path": "/remote/meta.duckdb",
                "cwd": "/app",
                "snapshots": [
                    {
                        "source": str(old_root),
                        "source_aliases": ["data/main"],
                        "snapshot": str(snapshot),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    new_root = tmp_path / "restored" / "main"
    metadata_out = tmp_path / "restored" / "system.db"

    result = restore_backup(
        manifest,
        {old_root: new_root},
        metadata_out,
        copy_snapshots=False,
        metadata_backup=metadata_backup,
    )

    assert result["metadata_backup"] == str(metadata_backup)
    connection = duckdb.connect(str(metadata_out), read_only=True)
    try:
        assert connection.execute(
            "SELECT location FROM catalog_database"
        ).fetchone()[0] == str(new_root)
        rows = connection.execute(
            "SELECT id, location FROM catalog_table ORDER BY id"
        ).fetchall()
        assert rows[0] == (1, str(new_root / "public" / "orders"))
    finally:
        connection.close()


def test_restore_rejects_missing_mapping(tmp_path):
    old_root = tmp_path / "old"
    old_root.mkdir()
    metadata = _metadata_backup(
        tmp_path / "metadata.duckdb",
        cwd=tmp_path,
        database_root=old_root,
        external=tmp_path / "external",
    )
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    manifest = tmp_path / "restore.json"
    manifest.write_text(
        json.dumps(
            {
                "format": RESTORE_MANIFEST_FORMAT,
                "metadata_path": str(metadata),
                "snapshots": [
                    {
                        "source": str(old_root),
                        "snapshot": str(snapshot),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RestoreError, match="missing destination"):
        restore_backup(
            manifest,
            {},
            tmp_path / "system.db",
        )


def test_restore_rolls_back_copied_data_on_pending_move(tmp_path):
    old_root = tmp_path / "old"
    old_root.mkdir()
    metadata = _metadata_backup(
        tmp_path / "metadata.duckdb",
        cwd=tmp_path,
        database_root=old_root,
        external=tmp_path / "external",
    )
    connection = duckdb.connect(str(metadata))
    connection.execute(
        "INSERT INTO catalog_move VALUES ('pending')"
    )
    connection.close()
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "part.parquet").write_bytes(b"data")
    manifest = tmp_path / "restore.json"
    manifest.write_text(
        json.dumps(
            {
                "format": RESTORE_MANIFEST_FORMAT,
                "metadata_path": str(metadata),
                "snapshots": [
                    {
                        "source": str(old_root),
                        "snapshot": str(snapshot),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    destination = tmp_path / "new"

    with pytest.raises(RestoreError, match="unfinished catalog moves"):
        restore_backup(
            manifest,
            {old_root: destination},
            tmp_path / "system.db",
        )

    assert not destination.exists()
    assert snapshot.joinpath("part.parquet").is_file()


def test_parse_path_mappings():
    mapping = parse_path_mappings(
        [f"/old/main=/new/main", f"relative=/other"]
    )
    assert mapping[next(iter(mapping))].is_absolute()
