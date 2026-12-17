from types import SimpleNamespace

from mdtpdb.core.dml.executor import DmlExecutor


def test_dml_table_lookup_is_case_insensitive():
    table = SimpleNamespace(name="Orders")
    metadata = SimpleNamespace(
        databases={
            "Demo": SimpleNamespace(
                name="Demo",
                schemas={
                    "Public": SimpleNamespace(
                        name="Public",
                        tables={"Orders": table},
                    )
                },
            )
        }
    )
    executor = DmlExecutor(lambda: metadata, catalog=object())

    assert executor._dml_table(["demo", "public", "orders"]) is table
    assert executor._dml_table(["missing", "public", "orders"]) is None
