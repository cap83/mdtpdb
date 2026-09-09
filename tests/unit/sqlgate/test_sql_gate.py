from build.lib.mdtpdb import sqlgate
from mdtpdb.catalog.metadata import *
from mdtpdb.catalog.duckdb_repository import *
from mdtpdb.core.session.sql_session import SQLSession
from mdtpdb.sqlgate.sql_gate import SQLGate, SQLGateException
import json
from dataclasses import asdict

import pytest

def create_test_metadata():

    metadata = Metadata.get()

    db = DatabaseMetadata(
        name="test_db",
        location="./test_db"
    )

    schema = db.add_schema(
        SchemaMetadata(
            database_id=0,
            name="public"
        )
    )

    table = schema.add_table(
        TableMetadata(
            schema_id=0,
            name="orders",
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

    metadata.add_database(db)

    return metadata

@pytest.mark.parametrize(
    "sql_in",
    [
        "select * from orders",
        "select * from public.orders",
        "select * from test_db.public.orders",
    ],
)
def test_replace(sql_in):
    create_test_metadata()

    session = SQLSession()
    session.set_current_db("test_db")

    sqlgate = SQLGate(session)

    ast = sqlgate.get_first_ast(sql_in)
    sql = sqlgate.transform(ast)

    assert sql == "SELECT * FROM read_parquet('./test_db/public/orders')"

