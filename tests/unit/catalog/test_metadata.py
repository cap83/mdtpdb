from mdtpdb.catalog.metadata import *
from mdtpdb.catalog.duckdb_repository import *
import json
from dataclasses import asdict

def create_test_metadata():

    metadata = Metadata.get()

    db = DatabaseMetadata(
        name="test_db",
        location="./test_db"
    )

    schema = db.add_schema(
        SchemaMetadata(
            database_id=0,
            name="test_schema"
        )
    )

    table = schema.add_table(
        TableMetadata(
            schema_id=0,
            name="test_table",
        )
    )

    table.add_column(
        ColumnMetadata(
            table_id=0,
            name="id",
            data_type="BIGINT",
            nullable=False,
            comment="",
            ordinal=0
        )
    )

    table.add_column(
        ColumnMetadata(
            table_id=0,
            name="amount",
            data_type="DECIMAL(10,2)",
            nullable=True,
            comment="",
            ordinal=1
        )
    )

    table.add_column(
        ColumnMetadata(
            table_id=0,
            name="created_at",
            data_type="TIMESTAMP",
            comment="",
            ordinal=2
        )
    )


    schema2 = db.add_schema(
        SchemaMetadata(
            database_id=0,
            name="dbo"
        )
    )

    table2 = schema2.add_table(
        TableMetadata(
            schema_id=0,
            name="orders",
        )
    )

    table2.add_column(
        ColumnMetadata(
            table_id=0,
            name="id",
            data_type="BIGINT",
            nullable=False,
            comment="",
            ordinal=0
        )
    )

    metadata.add_database(db)

    return metadata

def test_load():
    con = duckdb.connect("data/system.db")
    DuckDBMetadataRepository.reset_catalog_db(con)

    rep = DuckDBMetadataRepository(con)

    test_md = create_test_metadata()

    rep.save(test_md)

    rep.load()

    md = Metadata.get()

    s = json.dumps(
        asdict(md),
        indent=2,
        ensure_ascii=False
    )

    print(s)

def test_generator():

    print(SQLGenerator.create_table(UserMetadata))
    print(SQLGenerator.upsert(UserMetadata))
    print(SQLGenerator.select(UserMetadata))