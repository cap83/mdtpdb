import pytest
import sqlglot

from mdtpdb.catalog.commands import (
    CommandError,
    CreateDatabase,
    CreateSchema,
    CreateView,
    Drop,
    Grant,
    RegisterTable,
    ShowDatabases,
    ShowSchemas,
    ShowTables,
    parse_command,
)
from mdtpdb.sql.dialect import MdtpDuckDB


def test_create_database_with_location():
    command = parse_command("CREATE DATABASE analytics LOCATION 'C:/data/analytics'")

    assert isinstance(command, CreateDatabase)
    assert command.name == "analytics"
    assert command.location == "C:/data/analytics"
    assert command.if_not_exists is False


def test_create_database_if_not_exists():
    command = parse_command("create database if not exists analytics")

    assert command.name == "analytics"
    assert command.if_not_exists is True
    assert command.location is None


def test_create_schema():
    assert parse_command("CREATE SCHEMA marketing") == CreateSchema(
        name="marketing", if_not_exists=False
    )


def test_register_table_parts_and_tags():
    command = parse_command(
        "REGISTER TABLE sales.public.orders FROM 'C:/data/orders' TAGS ('a', 'b')"
    )

    assert isinstance(command, RegisterTable)
    assert command.parts == ["sales", "public", "orders"]
    assert command.location == "C:/data/orders"
    assert command.tags == ["a", "b"]


def test_create_external_table_maps_to_register():
    command = parse_command(
        "CREATE EXTERNAL TABLE sales.public.trips "
        "STORED AS PARQUET LOCATION 'C:/data/trips'"
    )

    assert isinstance(command, RegisterTable)
    assert command.parts == ["sales", "public", "trips"]
    assert command.location == "C:/data/trips"


def test_create_external_table_requires_location():
    with pytest.raises(CommandError):
        parse_command("CREATE EXTERNAL TABLE trips")


def test_register_table_simple_name():
    command = parse_command("REGISTER TABLE orders FROM 'C:/orders'")

    assert command.parts == ["orders"]
    assert command.tags == []


def test_grant_parsing():
    command = parse_command("GRANT SELECT ON sales.public.orders TO alice")

    assert isinstance(command, Grant)
    assert command.parts == ["sales", "public", "orders"]
    assert command.user == "alice"
    assert command.privileges == ["SELECT"]
    assert command.object_kind == "table"


def test_grant_on_schema():
    command = parse_command("GRANT CREATE ON SCHEMA public TO alice")

    assert isinstance(command, Grant)
    assert command.parts == ["public"]
    assert command.object_kind == "schema"
    assert command.privileges == ["CREATE"]


def test_create_view():
    command = parse_command("CREATE VIEW v AS SELECT id FROM orders")

    assert isinstance(command, CreateView)
    assert command.parts == ["v"]
    assert command.sql == "SELECT id FROM orders"


@pytest.mark.parametrize(
    "sql,kind,if_exists",
    [
        ("DROP TABLE orders", "table", False),
        ("DROP TABLE IF EXISTS public.orders", "table", True),
        ("DROP VIEW v", "view", False),
    ],
)
def test_drop(sql, kind, if_exists):
    command = parse_command(sql)

    assert isinstance(command, Drop)
    assert command.kind == kind
    assert command.if_exists == if_exists


@pytest.mark.parametrize(
    "sql,expected",
    [
        ("SHOW DATABASES", ShowDatabases),
        ("show schemas", ShowSchemas),
        ("SHOW TABLES", ShowTables),
    ],
)
def test_show_commands(sql, expected):
    assert isinstance(parse_command(sql), expected)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE t (a INT)",
        "SELECT 1",
        "INSERT INTO t VALUES (1)",
        "SELECT * FROM orders",
    ],
)
def test_ordinary_sql_is_not_a_catalog_command(sql):
    assert parse_command(sql) is None


def test_malformed_register_is_an_error():
    with pytest.raises(CommandError):
        parse_command("REGISTER TABLE orders")


def test_dialect_roundtrip_register_table():
    sql = "REGISTER TABLE s.t FROM 'C:/d' TAGS ('a', 'b')"

    assert sqlglot.parse_one(sql, read=MdtpDuckDB).sql(dialect=MdtpDuckDB) == sql


def test_dialect_roundtrip_create_database():
    sql = "CREATE DATABASE a LOCATION 'C:/d'"

    assert sqlglot.parse_one(sql, read=MdtpDuckDB).sql(dialect=MdtpDuckDB) == sql
