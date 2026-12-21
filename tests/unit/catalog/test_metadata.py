import duckdb
import pytest

from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository, SQLGenerator
from mdtpdb.catalog.metadata.sequence_manager import SequenceManager
from mdtpdb.catalog.metadata.model import (
    ColumnMetadata,
    DatabaseMetadata,
    GrantMetadata,
    Metadata,
    MetadataEntity,
    MetadataObject,
    RoleMetadata,
    RoleUserMetadata,
    SchemaMetadata,
    TableMetadata,
    UserMetadata,
)


def test_sequence_manager_reserves_system_oid_range():
    SequenceManager.reset()
    assert SequenceManager.next_oid() >= SequenceManager.FIRST_NORMAL_OID


@pytest.fixture
def catalog_con():
    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)
    yield con
    con.close()


def build_catalog() -> Metadata:
    Metadata.reset()
    md = Metadata.get()

    db = DatabaseMetadata(name="test_db", location="./test_db")
    schema = db.add_schema(SchemaMetadata(database_id=0, name="public"))

    table = schema.add_table(
        TableMetadata(
            schema_id=0,
            name="orders",
            tags=["sales", "demo"],
            partition_columns=["dt"],
        )
    )
    table.add_column(
        ColumnMetadata(
            table_id=0,
            name="id",
            data_type="BIGINT",
            nullable=False,
            ordinal=0,
        )
    )
    table.add_column(
        ColumnMetadata(
            table_id=0,
            name="amount",
            data_type="DECIMAL(10,2)",
            ordinal=1,
        )
    )

    md.add_database(db)

    user = UserMetadata(name="alice", password_hash="sha256$1$00$00", is_superuser=True)
    role = RoleMetadata(name="analyst")
    RoleUserMetadata(user_id=user.id, role_id=role.id)
    GrantMetadata(
        subject_oid=role.oid,
        object_kind="table",
        object_oid=table.oid,
        privilege="SELECT",
    )

    return md


def test_entity_types_come_from_classes():
    """Table types are derived from the class tree, with no separate registry."""
    types = MetadataEntity.all()

    assert MetadataEntity not in types
    assert len(types) == len(set(types))

    names = {t.__name__ for t in types}
    assert {"UserMetadata", "GrantMetadata", "TableMetadata"} <= names

    for cls in types:
        assert cls.__tablename__.startswith("catalog_")


def test_ensure_catalog_db_creates_one_table_per_type(catalog_con):
    tables = {
        row[0]
        for row in catalog_con.execute(
            "select table_name from information_schema.tables"
        ).fetchall()
    }

    for cls in MetadataEntity.all():
        assert cls.__tablename__ in tables


def test_roundtrip(catalog_con):
    md = build_catalog()
    repo = DuckDBMetadataRepository(catalog_con)

    repo.save(md)
    loaded = repo.load()

    table = loaded.get_table("test_db", "public", "orders")
    assert table is not None
    assert table.tags == ["sales", "demo"]
    assert table.partition_columns == ["dt"]
    assert table.location is None
    assert [c.name for c in table.columns] == ["id", "amount"]
    assert [c.data_type for c in table.columns] == ["BIGINT", "DECIMAL(10,2)"]

    users = MetadataObject.catalog.get_all(UserMetadata)
    assert len(users) == 1
    assert users[0].is_superuser is True

    grants = MetadataObject.catalog.get_all(GrantMetadata)
    assert len(grants) == 1
    assert grants[0].privilege == "SELECT"
    assert grants[0].object_kind == "table"


def test_save_after_load_still_writes(catalog_con):
    """
    Regression: load() must not clear the set of types, otherwise save()
    after loading silently writes nothing.
    """
    md = build_catalog()
    repo = DuckDBMetadataRepository(catalog_con)

    repo.save(md)
    repo.load()

    Metadata.get().add_database(DatabaseMetadata(name="second", location="./second"))
    repo.save()

    count = catalog_con.execute("select count(*) from catalog_database").fetchone()[0]
    assert count == 2


def test_explicit_table_location_roundtrip(catalog_con):
    Metadata.reset()
    md = Metadata.get()

    db = md.add_database(DatabaseMetadata(name="d", location="./d"))
    schema = db.add_schema(SchemaMetadata(database_id=0, name="public"))
    schema.add_table(TableMetadata(schema_id=0, name="t", location="C:/data/t"))

    repo = DuckDBMetadataRepository(catalog_con)
    repo.save(md)

    loaded = repo.load()
    table = loaded.get_table("d", "public", "t")

    assert table is not None
    assert table.location == "C:/data/t"


def test_navigation_fields_are_not_stored():
    """Navigation dicts/lists must not leak into the catalog DDL."""
    names = [f.name for f in SQLGenerator.storage_fields(TableMetadata)]

    assert "columns" not in names
    assert "tags" in names
    assert "partition_columns" in names
    assert "tables" not in [f.name for f in SQLGenerator.storage_fields(SchemaMetadata)]


def test_sql_generator_primary_key_and_boolean():
    sql = SQLGenerator.create_table_if_not_exists(UserMetadata)

    assert "id INTEGER PRIMARY KEY" in sql
    assert "is_superuser BOOLEAN" in sql
    assert "password_hash VARCHAR" in sql
