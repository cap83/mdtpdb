import duckdb

from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import (
    DatabaseMetadata,
    Metadata,
    MetadataObject,
    SchemaMetadata,
    TableMetadata,
)


def test_save_changes_writes_only_dirty_objects():
    Metadata.reset()
    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)
    repository = DuckDBMetadataRepository(con)

    db = Metadata.get().add_database(
        DatabaseMetadata(name="main", location="/tmp/main")
    )
    schema = db.add_schema(SchemaMetadata(database_id=db.id, name="public"))
    first = TableMetadata(
        schema_id=schema.id,
        name="first",
        location="/tmp/main/public/first",
    )
    schema.add_table(first)

    repository.save()
    assert con.execute("select count(*) from catalog_table").fetchone()[0] == 1

    second = TableMetadata(
        schema_id=schema.id,
        name="second",
        location="/tmp/main/public/second",
    )
    schema.add_table(second)
    repository.save_changes()
    assert con.execute("select count(*) from catalog_table").fetchone()[0] == 2

    first.files = ["part-0.parquet"]
    repository.save_changes()
    assert con.execute(
        "select files from catalog_table where name = 'first'"
    ).fetchone()[0] == '["part-0.parquet"]'

    MetadataObject.catalog.remove(second)
    repository.save_changes()
    assert con.execute("select count(*) from catalog_table").fetchone()[0] == 1
    assert con.execute(
        "select count(*) from catalog_table where name = 'second'"
    ).fetchone()[0] == 0

    con.close()


def test_dirty_changes_are_not_cleared_on_failed_save():
    Metadata.reset()
    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)
    repository = DuckDBMetadataRepository(con)

    db = Metadata.get().add_database(
        DatabaseMetadata(name="main", location="/tmp/main")
    )
    schema = db.add_schema(SchemaMetadata(database_id=db.id, name="public"))
    schema.add_table(
        TableMetadata(
            schema_id=schema.id,
            name="first",
            location="/tmp/main/public/first",
        )
    )

    con.execute("drop table catalog_table")
    try:
        repository.save_changes()
    except Exception:
        pass
    else:
        raise AssertionError("save_changes must fail without catalog_table")

    changed, _ = MetadataObject.catalog.changes()
    assert changed
    con.close()
