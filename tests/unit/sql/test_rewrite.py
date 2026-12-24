import pytest

from mdtpdb.catalog.metadata.model import (
    ColumnMetadata,
    DatabaseMetadata,
    GrantMetadata,
    Metadata,
    RoleMetadata,
    RoleUserMetadata,
    SchemaMetadata,
    TableMetadata,
    UserMetadata,
    ViewMetadata,
)
from mdtpdb.sql.rewrite import (
    PermissionChecker,
    RewriteError,
    SessionContext,
    rewrite_sql,
)


def build_metadata():
    Metadata.reset()
    md = Metadata.get()

    db = md.add_database(DatabaseMetadata(name="db", location="C:/data/db"))
    schema = db.add_schema(SchemaMetadata(database_id=0, name="public"))

    orders = schema.add_table(
        TableMetadata(schema_id=0, name="orders", location="C:/data/orders")
    )
    customers = schema.add_table(
        TableMetadata(schema_id=0, name="customers", location="C:/data/customers")
    )
    archived_orders = schema.add_table(
        TableMetadata(
            schema_id=0,
            name="archived_orders",
            location="C:/data/archived_orders",
        )
    )

    for table in (orders, customers, archived_orders):
        table.add_column(
            ColumnMetadata(
                table_id=0,
                name="id",
                data_type="BIGINT",
                ordinal=0,
            )
        )

    return md, db, schema, orders, customers


CONTEXT = SessionContext(database="db", schema="public")


def rewritten(sql, metadata=None, **kwargs):
    md = metadata or build_metadata()[0]
    return rewrite_sql(sql, md, kwargs.pop("context", CONTEXT), **kwargs)


def test_simple_table_is_replaced():
    sql = rewritten("select * from orders")

    assert sql.lower() == "select * from read_parquet('c:/data/orders')"


def test_manifest_files_are_used():
    md, db, schema, orders, _ = build_metadata()
    orders.files = ["part-a.parquet", "part-b.parquet"]

    sql = rewritten("select * from orders", md)

    assert (
        "read_parquet(['c:/data/orders/part-a.parquet', "
        "'c:/data/orders/part-b.parquet'])"
    ) in sql.lower()


def test_alias_is_preserved():
    sql = rewritten("select * from orders o")

    assert "read_parquet('c:/data/orders') as o" in sql.lower()


def test_schema_qualified_column_uses_implicit_alias():
    sql = rewritten(
        "select public.orders.id from public.orders",
        implicit_alias=True,
    ).lower()

    assert "select orders.id" in sql
    assert "public.orders.id" not in sql
    assert "read_parquet('c:/data/orders') as orders" in sql


@pytest.mark.parametrize(
    "sql",
    [
        "select * from orders",
        "select * from public.orders",
        "select * from db.public.orders",
    ],
)
def test_all_qualifications(sql):
    assert "read_parquet('c:/data/orders')" in rewritten(sql).lower()


def test_join_rewrites_every_table():
    sql = rewritten(
        "select * from orders o join customers c on o.id = c.id"
    )

    assert "read_parquet('c:/data/orders')" in sql.lower()
    assert "read_parquet('c:/data/customers')" in sql.lower()


def test_temp_table_with_column_list_keeps_target():
    sql = rewritten("create temp table t (a int, b varchar)")

    assert sql.upper().startswith("CREATE TABLE T")
    assert "read_parquet" not in sql.lower()


def test_ctas_persists_target_and_rewrites_source():
    sql = rewritten("create temp table t as select * from orders")

    # TEMP is dropped: the table is stored in the per-session DuckDB file.
    assert sql.upper().startswith("CREATE TABLE T AS")
    assert "TEMPORARY" not in sql.upper()
    assert "read_parquet('c:/data/orders')" in sql.lower()


def test_explain_is_rewritten():
    sql = rewritten("EXPLAIN SELECT count(*) FROM orders")

    assert sql.upper().startswith("EXPLAIN SELECT")
    assert "read_parquet('c:/data/orders')" in sql.lower()


def test_explain_analyze_is_rewritten():
    sql = rewritten("EXPLAIN ANALYZE SELECT count(*) FROM orders")

    assert sql.upper().startswith("EXPLAIN ANALYZE SELECT")
    assert "read_parquet('c:/data/orders')" in sql.lower()


def test_describe_is_rewritten_to_select():
    sql = rewritten("describe orders")

    assert sql.upper().startswith("DESCRIBE SELECT * FROM")
    assert "read_parquet('c:/data/orders')" in sql.lower()


def test_insert_into_temp_table_with_column_list():
    sql = rewritten(
        "insert into t (a) values (1)",
        temp_tables={"t"},
    )

    assert "insert into t" in sql.lower()


def test_temp_table_is_not_rewritten():
    sql = rewritten("select * from t", temp_tables={"t"})

    assert sql.lower() == "select * from t"


def test_cte_shadows_catalog_table():
    sql = rewritten(
        "with orders as (select * from customers) select * from orders"
    ).lower()

    assert "read_parquet('c:/data/customers')" in sql
    assert "read_parquet('c:/data/orders')" not in sql


def test_cte_definition_still_rewrites_physical_sources():
    sql = rewritten(
        "with archived as (select * from orders) select * from archived"
    ).lower()

    assert "read_parquet('c:/data/orders')" in sql


def test_nested_cte_shadows_in_its_own_scope():
    sql = rewritten(
        "select * from ("
        "  with orders as (select * from customers)"
        "  select * from orders"
        ") x"
    ).lower()

    assert "read_parquet('c:/data/customers')" in sql
    assert "read_parquet('c:/data/orders')" not in sql


def test_same_cte_name_in_different_scopes():
    sql = rewritten(
        "select * from ("
        "  with orders as (select * from customers)"
        "  select * from orders"
        ") x cross join ("
        "  with orders as (select * from archived_orders)"
        "  select * from orders"
        ") y"
    ).lower()

    assert "read_parquet('c:/data/customers')" in sql
    assert "read_parquet('c:/data/archived_orders')" in sql
    assert "read_parquet('c:/data/orders')" not in sql


def test_recursive_cte_is_not_a_catalog_table():
    sql = rewritten(
        "with recursive t as ("
        "  select 1 as n union all select n + 1 from t where n < 3"
        ") select * from t"
    ).lower()

    assert "read_parquet" not in sql


def test_recursive_cte_shadowing_catalog_name():
    sql = rewritten(
        "with recursive orders as ("
        "  select 1 as n union all select n + 1 from orders where n < 3"
        ") select * from orders"
    ).lower()

    assert "read_parquet" not in sql


def test_cte_is_visible_in_correlated_subquery():
    sql = rewritten(
        "with orders as (select * from customers)"
        " select * from orders o"
        " where exists (select 1 from orders x where x.id = o.id)"
    ).lower()

    assert "read_parquet('c:/data/customers')" in sql
    assert "read_parquet('c:/data/orders')" not in sql


def test_cte_alias_is_preserved_and_not_rewritten():
    sql = rewritten(
        "with x as (select * from customers) select * from x as y"
    ).lower()

    assert "read_parquet('c:/data/customers')" in sql
    assert "as y" in sql


def test_trailing_comment_after_semicolon_is_not_a_statement():
    sql = rewritten("select 1; -- expected answer")

    assert "read_parquet" not in sql.lower()
    assert "expected answer" not in sql.lower()


def test_unknown_table_is_an_error():
    with pytest.raises(RewriteError) as exc:
        rewritten("select * from missing")

    assert exc.value.code == "42P01"


def test_unknown_schema_is_an_error():
    with pytest.raises(RewriteError) as exc:
        rewritten("select * from nope.orders")

    assert exc.value.code == "3F000"


def test_direct_file_access_is_blocked():
    with pytest.raises(RewriteError) as exc:
        rewritten("select * from read_parquet('C:/secret')")

    assert exc.value.code == "42501"


@pytest.mark.parametrize(
    "sql",
    [
        "select * from read_parquet('C:/secret')",
        "select * from parquet_scan('C:/secret')",
        "select * from query('select * from read_parquet(''C:/secret'')')",
        "select * from query_table('orders')",
        "select * from glob('C:/**')",
        "select * from parquet_metadata('C:/secret.parquet')",
        "select * from parquet_schema('C:/secret.parquet')",
        "select * from read_duckdb('C:/secret.db')",
        "select * from sniff_csv('C:/secret.csv')",
        "select * from read_json_objects('C:/secret.json')",
        "select * from read_text('C:/secret.txt')",
        "select * from sqlite_scan('C:/secret.db', 't')",
        "select json_execute_serialized_sql('x')",
        "select json_deserialize_sql('x')",
        "pragma enable_profiling='json'",
        "pragma enable_logging='C:/log'",
    ],
)
def test_forbidden_functions_are_blocked_everywhere(sql):
    with pytest.raises(RewriteError) as exc:
        rewritten(sql)

    assert exc.value.code == "42501"
    assert "is not allowed" in str(exc.value)


def test_pg_get_keywords_is_stubbed():
    sql = rewritten("select word from pg_catalog.pg_get_keywords()")

    assert "where 1 = 0" in sql.lower()
    assert "word" in sql.lower()


def test_normal_functions_are_still_allowed():
    sql = rewritten("select lower(category), count(*) from orders group by 1")

    assert "read_parquet('c:/data/orders')" in sql.lower()


def test_attach_is_not_allowed():
    with pytest.raises(RewriteError) as exc:
        rewritten("attach 'C:/x.db' as x")

    assert exc.value.code == "0A000"


def test_plain_create_table_requires_temp():
    with pytest.raises(RewriteError) as exc:
        rewritten("create table t as select * from orders")

    assert exc.value.code == "0A000"


def test_view_is_inlined():
    md, db, schema, _, _ = build_metadata()
    schema.add_view(
        ViewMetadata(
            schema_id=schema.id,
            name="v",
            sql="select id from orders",
        )
    )

    sql = rewritten("select * from v", md).lower()

    assert "read_parquet('c:/data/orders')" in sql
    assert "as v" in sql


def test_multiple_statements_are_rejected():
    with pytest.raises(RewriteError) as exc:
        rewritten("select 1; select 2")

    assert exc.value.code == "42601"


def test_grant_on_table_allows_access():
    md, db, schema, orders, _ = build_metadata()
    alice = UserMetadata(name="alice")
    GrantMetadata(
        subject_oid=alice.oid,
        object_kind="table",
        object_oid=orders.oid,
        privilege="SELECT",
    )

    sql = rewritten(
        "select * from orders",
        md,
        context=SessionContext(user="alice", database="db"),
    )

    assert "read_parquet('c:/data/orders')" in sql.lower()


def test_grant_on_other_table_denies_access():
    md, db, schema, orders, customers = build_metadata()
    alice = UserMetadata(name="alice")
    GrantMetadata(
        subject_oid=alice.oid,
        object_kind="table",
        object_oid=customers.oid,
        privilege="SELECT",
    )

    with pytest.raises(RewriteError) as exc:
        rewritten(
            "select * from orders",
            md,
            context=SessionContext(user="alice", database="db"),
        )

    assert exc.value.code == "42501"


def test_grant_on_schema_allows_contained_tables():
    md, db, schema, orders, _ = build_metadata()
    alice = UserMetadata(name="alice")
    GrantMetadata(
        subject_oid=alice.oid,
        object_kind="schema",
        object_oid=schema.oid,
        privilege="SELECT",
    )

    sql = rewritten(
        "select * from orders",
        md,
        context=SessionContext(user="alice", database="db"),
    )

    assert "read_parquet('c:/data/orders')" in sql.lower()


def test_superuser_ignores_grants():
    md, db, schema, orders, customers = build_metadata()
    bob = UserMetadata(name="bob", is_superuser=True)

    # a foreign grant exists, so privileges are already enabled
    GrantMetadata(
        subject_oid=bob.oid,
        object_kind="table",
        object_oid=customers.oid,
        privilege="SELECT",
    )

    sql = rewritten(
        "select * from orders",
        md,
        context=SessionContext(user="bob", database="db"),
    )

    assert "read_parquet('c:/data/orders')" in sql.lower()


def test_no_grants_is_denied_for_named_user():
    md, db, schema, orders, _ = build_metadata()
    UserMetadata(name="alice")

    with pytest.raises(RewriteError) as exc:
        rewritten(
            "select * from orders",
            md,
            context=SessionContext(user="alice", database="db"),
        )

    assert exc.value.code == "42501"


def test_legacy_location_is_built_from_database():
    md = Metadata.get()
    db = md.add_database(DatabaseMetadata(name="db", location="C:/data/db"))
    schema = db.add_schema(SchemaMetadata(database_id=0, name="public"))
    schema.add_table(TableMetadata(schema_id=0, name="legacy"))

    sql = rewritten(
        "select * from legacy",
        md,
        context=SessionContext(database="db"),
    )

    assert "c:/data/db/public/legacy" in sql.lower()


def test_role_grant_is_inherited_by_member():
    md, db, schema, orders, _ = build_metadata()
    alice = UserMetadata(name="alice")
    role = RoleMetadata(name="analysts")
    GrantMetadata(
        subject_oid=role.oid,
        object_kind="table",
        object_oid=orders.oid,
        privilege="SELECT",
    )

    with pytest.raises(RewriteError) as exc:
        rewritten(
            "select * from orders",
            md,
            context=SessionContext(user="alice", database="db"),
        )
    assert exc.value.code == "42501"

    RoleUserMetadata(user_id=alice.id, role_id=role.id)

    sql = rewritten(
        "select * from orders",
        md,
        context=SessionContext(user="alice", database="db"),
    )
    assert "read_parquet('c:/data/orders')" in sql.lower()


def test_table_owner_can_read_without_explicit_grant():
    md, db, schema, orders, _ = build_metadata()
    alice = UserMetadata(name="alice")
    orders.owner_oid = alice.oid

    sql = rewritten(
        "select * from orders",
        md,
        context=SessionContext(user="alice", database="db"),
    )
    assert "read_parquet('c:/data/orders')" in sql.lower()


def test_schema_owner_can_create_objects():
    md, db, schema, _, _ = build_metadata()
    alice = UserMetadata(name="alice")
    schema.owner_oid = alice.oid

    PermissionChecker(md, "alice").check(("CREATE",), db, schema)

@pytest.mark.parametrize(
    "sql",
    [
        "SET autoload_known_extensions = true",
        "SET autoinstall_known_extensions = true",
        "SET extension_directory = '/tmp/evil'",
        "SET allow_unsigned_extensions = true",
        "PRAGMA autoload_known_extensions = true",
        "PRAGMA extension_directory = '/tmp/evil'",
    ],
)
def test_extension_settings_are_administrator_controlled(sql):
    with pytest.raises(RewriteError) as exc:
        rewritten(sql)

    assert exc.value.code == "0A000"
    assert "extension settings are administrator-controlled" in str(
        exc.value
    )
