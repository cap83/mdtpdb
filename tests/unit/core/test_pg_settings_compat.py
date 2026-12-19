import pyarrow as pa

from mdtpdb.protocols.postgres.pg_settings import settings_query, settings_table


def test_settings_table_has_postgres_columns():
    table = settings_table()
    assert table.schema.field("name").type == pa.string()
    assert table.schema.field("reset_val").type == pa.string()
    assert table.schema.field("enumvals").type == pa.list_(pa.string())


def test_unqualified_search_path_lookup():
    table = settings_query("SELECT reset_val FROM pg_settings WHERE name = 'search_path'")
    assert table is not None
    assert table.to_pydict() == {"reset_val": ["public"]}


def test_schema_qualified_settings_query_and_filter():
    table = settings_query(
        "SELECT name, setting FROM pg_catalog.pg_settings "
        "WHERE name IN ('search_path', 'TimeZone') ORDER BY name"
    )
    assert table is not None
    assert table.to_pydict() == {
        "name": ["TimeZone", "search_path"],
        "setting": ["UTC", "public"],
    }


def test_settings_query_rejects_user_table_join():
    assert settings_query("SELECT * FROM pg_settings s JOIN t ON true") is None


def test_catalog_fallback_keeps_projection():
    from mdtpdb.protocols.postgres.parsing import catalog_fallback_table

    table = catalog_fallback_table(
        "SELECT oid, relname FROM pg_catalog.pg_does_not_exist"
    )
    assert table is not None
    assert table.num_rows == 0
    assert table.schema.names == ["oid", "relname"]
    assert table.schema.field("oid").type == pa.int64()
    assert table.schema.field("relname").type == pa.string()
