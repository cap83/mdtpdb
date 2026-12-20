import pytest
import sqlglot

from mdtpdb.catalog.api.commands import (
    AlterDefaultPrivileges,
    AlterObjectRename,
    AlterObjectSchema,
    CreateTable,
    DetachTable,
    AlterOwner,
    CommandError,
    CreateDatabase,
    CreateSchema,
    CreateTableAs,
    CreateView,
    Drop,
    Grant,
    RegisterTable,
    ReassignOwned,
    parse_create_table_as,
    ShowDatabases,
    ShowSchemas,
    ShowTables,
    TruncateTable,
    parse_command,
)
from mdtpdb.sql.dialect import MdtpDuckDB


def test_alter_default_privileges_parsing():
    command = parse_command(
        "ALTER DEFAULT PRIVILEGES "
        "FOR ROLE bob IN SCHEMA public "
        "GRANT SELECT, INSERT ON TABLES TO alice"
    )

    assert isinstance(command, AlterDefaultPrivileges)
    assert command.owner == "bob"
    assert command.schemas == ["public"]
    assert command.privileges == ["SELECT", "INSERT"]
    assert command.object_kind == "table"
    assert command.grantees == ["alice"]
    assert command.revoke is False


def test_alter_default_privileges_revoke_and_schemas():
    command = parse_command(
        "ALTER DEFAULT PRIVILEGES "
        "IN SCHEMA reporting "
        "REVOKE SELECT ON SCHEMAS FROM alice"
    )

    assert command.revoke is True
    assert command.object_kind == "schema"
    assert command.schemas == ["reporting"]
    assert command.privileges == ["SELECT"]


def test_alter_default_privileges_rejects_unsupported_kind():
    with pytest.raises(CommandError):
        parse_command("ALTER DEFAULT PRIVILEGES GRANT SELECT ON SEQUENCES TO alice")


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


def test_grant_view_parsing():
    command = parse_command("GRANT SELECT ON VIEW analytics.public.v TO alice")

    assert isinstance(command, Grant)
    assert command.object_kind == "view"
    assert command.parts == ["analytics", "public", "v"]
    assert command.user == "alice"
    assert command.privileges == ["SELECT"]


def test_revoke_parsing():
    command = parse_command("REVOKE SELECT ON TABLE sales.public.orders FROM alice")

    assert isinstance(command, Grant)
    assert command.revoke is True
    assert command.parts == ["sales", "public", "orders"]
    assert command.user == "alice"
    assert command.privileges == ["SELECT"]


def test_create_table_as_parsing():
    command = parse_create_table_as(
        "CREATE TABLE analytics.public.persisted AS SELECT id FROM tmp"
    )

    assert isinstance(command, CreateTableAs)
    assert command.parts == ["analytics", "public", "persisted"]
    assert command.select_sql.lower().startswith("select")
    assert command.replace is False
    assert command.if_not_exists is False


def test_create_table_as_unwraps_parenthesized_query():
    command = parse_create_table_as(
        'CREATE TABLE "dbt_smoke"."dbt_test"."orders__dbt_tmp" '
        'AS (SELECT id FROM public.orders)'
    )

    assert isinstance(command, CreateTableAs)
    assert command.parts == ["dbt_smoke", "dbt_test", "orders__dbt_tmp"]
    assert command.select_sql == "SELECT id FROM public.orders"


def test_create_or_replace_table_as_parsing():
    command = parse_create_table_as(
        "CREATE OR REPLACE TABLE persisted AS SELECT 1 AS id"
    )

    assert command.replace is True
    assert command.parts == ["persisted"]


def test_create_table_if_not_exists_as_parsing():
    command = parse_create_table_as(
        "CREATE TABLE IF NOT EXISTS persisted AS SELECT 1 AS id"
    )

    assert command.if_not_exists is True


def test_temporary_table_is_not_promoted():
    assert parse_create_table_as("CREATE TEMP TABLE t AS SELECT 1") is None
    assert parse_create_table_as("CREATE TABLE t (a INT)") is None
    assert parse_create_table_as("SELECT 1") is None


def test_create_view():
    command = parse_command("CREATE VIEW v AS SELECT id FROM orders")

    assert isinstance(command, CreateView)
    assert command.parts == ["v"]
    assert command.sql == "SELECT id FROM orders"


def test_create_view_unwraps_parenthesized_query():
    command = parse_command(
        'CREATE VIEW "dbt_smoke"."dbt_test"."orders__dbt_tmp" '
        "AS (SELECT id FROM public.orders)"
    )

    assert isinstance(command, CreateView)
    assert command.parts == ["dbt_smoke", "dbt_test", "orders__dbt_tmp"]
    assert command.sql == "SELECT id FROM public.orders"


@pytest.mark.parametrize(
    "sql,kind,parts,new_name",
    [
        (
            'ALTER TABLE "dbt_smoke"."dbt_test"."orders__dbt_tmp" '
            'RENAME TO "orders"',
            "table",
            ["dbt_smoke", "dbt_test", "orders__dbt_tmp"],
            "orders",
        ),
        (
            'ALTER VIEW "dbt_smoke"."dbt_test"."orders__dbt_tmp" '
            'RENAME TO "orders"',
            "view",
            ["dbt_smoke", "dbt_test", "orders__dbt_tmp"],
            "orders",
        ),
    ],
)
def test_alter_object_rename_parsing(sql, kind, parts, new_name):
    command = parse_command(sql)

    assert command == AlterObjectRename(
        kind=kind,
        parts=parts,
        new_name=new_name,
    )


def test_alter_rename_ignores_leading_query_comment():
    command = parse_command(
        '/* {"app": "dbt", "node_id": "model.x"} */\n'
        'ALTER TABLE "dbt_smoke"."dbt_test"."orders__dbt_tmp" '
        'RENAME TO "orders"'
    )

    assert command == AlterObjectRename(
        kind="table",
        parts=["dbt_smoke", "dbt_test", "orders__dbt_tmp"],
        new_name="orders",
    )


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
    "sql,kind,parts,if_exists,cascade",
    [
        ("DROP DATABASE db", "database", ["db"], False, False),
        (
            'DROP DATABASE IF EXISTS "db-x"',
            "database",
            ["db-x"],
            True,
            False,
        ),
        ("DROP SCHEMA sales", "schema", ["sales"], False, False),
        (
            "DROP SCHEMA db.sales CASCADE",
            "schema",
            ["db", "sales"],
            False,
            True,
        ),
        (
            "DROP SCHEMA IF EXISTS sales RESTRICT",
            "schema",
            ["sales"],
            True,
            False,
        ),
        (
            "DROP EXTERNAL TABLE staging.ext",
            "table",
            ["staging", "ext"],
            False,
            False,
        ),
        (
            "DROP TABLE public.orders CASCADE",
            "table",
            ["public", "orders"],
            False,
            True,
        ),
    ],
)
def test_drop_object_variants(sql, kind, parts, if_exists, cascade):
    command = parse_command(sql)

    assert isinstance(command, Drop)
    assert command.kind == kind
    assert command.parts == parts
    assert command.if_exists == if_exists
    assert command.cascade == cascade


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
        # CREATE TABLE with columns is now a catalog command.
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


@pytest.mark.parametrize(
    "sql,kind,parts,owner",
    [
        ("ALTER TABLE public.orders OWNER TO alice", "table", ["public", "orders"], "alice"),
        ("ALTER VIEW public.v OWNER TO bob", "view", ["public", "v"], "bob"),
        ("ALTER SCHEMA public OWNER TO CURRENT_USER", "schema", ["public"], "CURRENT_USER"),
        ("ALTER DATABASE demo OWNER TO bob", "database", ["demo"], "bob"),
    ],
)
def test_alter_owner_parsing(sql, kind, parts, owner):
    command = parse_command(sql)
    assert isinstance(command, AlterOwner)
    assert command.kind == kind
    assert command.parts == parts
    assert command.owner == owner


def test_reassign_owned_parsing():
    command = parse_command("REASSIGN OWNED BY alice TO bob")
    assert command == ReassignOwned(old_owner="alice", new_owner="bob")


def test_create_table_columns_parsing():
    command = parse_command(
        'CREATE TABLE public.candle ("time" TIME NULL, volume BIGINT)'
    )
    assert isinstance(command, CreateTable)
    assert command.parts == ["public", "candle"]
    assert "time" in command.columns_sql
    assert "volume" in command.columns_sql


def test_alter_object_set_schema_parsing():
    table = parse_command("ALTER TABLE public.orders SET SCHEMA archive")
    assert table == AlterObjectSchema(
        kind="table",
        parts=["public", "orders"],
        new_schema="archive",
    )

    view = parse_command(
        'ALTER VIEW "sales"."monthly report" SET SCHEMA "archive"'
    )
    assert view == AlterObjectSchema(
        kind="view",
        parts=["sales", "monthly report"],
        new_schema="archive",
    )


def test_set_schema_requires_an_object_kind():
    assert parse_command("ALTER SCHEMA public SET SCHEMA archive") is None


def test_truncate_table_parsing():
    command = parse_command("TRUNCATE TABLE public.events")
    assert isinstance(command, TruncateTable)
    assert command.parts == ["public", "events"]


def test_detach_table_parsing():
    command = parse_command(
        "DETACH TABLE public.events TO '/app/data/archive/events'"
    )
    assert isinstance(command, DetachTable)
    assert command.parts == ["public", "events"]
    assert command.target == "/app/data/archive/events"
