
from build.lib.mdtpdb import sqlgate
from mdtpdb.catalog.metadata import *
import duckdb
import mdtpdb.storage.folder_parquet as fp

import json
from dataclasses import asdict

import pytest

# @pytest.mark.parametrize(
#     "sql_in",
#     [
#         "select * from orders",
#         "select * from public.orders",
#         "select * from test_db.public.orders",
#     ],
# )


def test_load_meta_from_folder():
    con = duckdb.connect(":memory")
    columns = fp.load_parquet_metadata(con, './data/examples/main/yellow_tripdata', True)

    for col in columns:
        col.table_id = 10

    print(columns)
    # create_test_metadata()
    #
    # session = SQLSession()
    # session.set_current_db("test_db")
    #
    # sqlgate = SQLGate(session)
    #
    # ast = sqlgate.get_first_ast(sql_in)
    # sql = sqlgate.transform(ast)
    #
    # assert sql == "SELECT * FROM read_parquet('./test_db/public/orders')"

