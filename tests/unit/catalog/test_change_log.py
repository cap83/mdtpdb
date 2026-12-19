import json

import duckdb

from mdtpdb.catalog.persistence.duckdb_repository import (
    CHANGE_LOG_TABLE,
    DuckDBMetadataRepository,
)
from mdtpdb.catalog.metadata.model import (
    DatabaseMetadata,
    Metadata,
    MetadataObject,
    SchemaMetadata,
    TableMetadata,
)
from mdtpdb.catalog.metadata.codec import decode_change_set


def _repository():
    Metadata.reset()
    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)
    repository = DuckDBMetadataRepository(con)
    metadata = Metadata.get()
    db = metadata.add_database(
        DatabaseMetadata(name="main", location="/tmp/main")
    )
    schema = db.add_schema(SchemaMetadata(database_id=db.id, name="public"))
    return con, repository, metadata, schema


def test_save_changes_assigns_monotonic_version_and_logs_changes():
    con, repository, _metadata, schema = _repository()
    first = TableMetadata(
        schema_id=schema.id,
        name="first",
        location="/tmp/main/public/first",
    )
    schema.add_table(first)

    version = repository.save_changes()
    assert version == 1
    assert repository.current_version() == 1
    row = con.execute(
        f"SELECT version, payload FROM {CHANGE_LOG_TABLE} ORDER BY version"
    ).fetchall()
    assert [item[0] for item in row] == [1]
    first_payload = decode_change_set(json.loads(row[0][1]))
    assert [type(obj).__name__ for obj in first_payload["entities"]] == [
        "DatabaseMetadata",
        "SchemaMetadata",
        "TableMetadata",
    ]
    assert first_payload["deleted"] == []

    first.files = ["part-0.parquet"]
    assert repository.save_changes() == 2
    payload = decode_change_set(
        json.loads(
            con.execute(
                f"SELECT payload FROM {CHANGE_LOG_TABLE} WHERE version = 2"
            ).fetchone()[0]
        )
    )
    assert len(payload["entities"]) == 1
    changed_table = payload["entities"][0]
    assert changed_table.name == "first"
    assert changed_table.files == ["part-0.parquet"]

    MetadataObject.catalog.remove(first)
    assert repository.save_changes() == 3
    payload = decode_change_set(
        json.loads(
            con.execute(
                f"SELECT payload FROM {CHANGE_LOG_TABLE} WHERE version = 3"
            ).fetchone()[0]
        )
    )
    assert payload["entities"] == []
    assert payload["deleted"] == [{"kind": "TableMetadata", "id": first.id}]
    assert [version for version, _ in repository.change_log_after(1)] == [2, 3]
    con.close()


def test_failed_save_does_not_append_change_log_or_clear_dirty_state():
    con, repository, _metadata, schema = _repository()
    schema.add_table(
        TableMetadata(
            schema_id=schema.id,
            name="first",
            location="/tmp/main/public/first",
        )
    )
    con.execute("DROP TABLE catalog_table")
    try:
        repository.save_changes()
    except Exception:
        pass
    else:
        raise AssertionError("save_changes must fail without catalog_table")

    assert repository.current_version() == 0
    assert MetadataObject.catalog.changes()[0]
    con.close()
