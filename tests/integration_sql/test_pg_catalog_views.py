"""Every PostgreSQL catalog relation must at least answer without an error.

The catalog is served by DataFusion; this test is the compatibility contract
for the relations DBeaver, psql and JDBC metadata code touch. Individual
providers may return real rows or an empty stub, but no relation may surface a
42P01/XX000 to the client.
"""

from __future__ import annotations

import os
import uuid

import pytest

from live_server import LiveServer

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=2)
    try:
        server.start()
        server.connect_admin().close()
        yield server
    finally:
        server.close()

PG_CATALOG_VIEWS = [
    "pg_aggregate", "pg_am", "pg_amop", "pg_amproc", "pg_attrdef",
    "pg_attribute", "pg_authid", "pg_auth_members", "pg_cast", "pg_class",
    "pg_collation", "pg_constraint", "pg_conversion", "pg_database",
    "pg_default_acl", "pg_depend", "pg_description", "pg_enum",
    "pg_extension", "pg_foreign_data_wrapper", "pg_foreign_server",
    "pg_foreign_table", "pg_index", "pg_indexes", "pg_inherits",
    "pg_init_privs", "pg_language", "pg_locks", "pg_matviews",
    "pg_namespace", "pg_opclass", "pg_operator", "pg_opfamily",
    "pg_partitioned_table", "pg_policy", "pg_proc", "pg_publication",
    "pg_range", "pg_rewrite", "pg_roles", "pg_rules", "pg_sequence",
    "pg_settings", "pg_shadow", "pg_shdescription", "pg_stat_activity",
    "pg_stat_all_tables", "pg_stat_database", "pg_tablespace",
    "pg_transform", "pg_trigger", "pg_ts_config", "pg_ts_dict",
    "pg_ts_parser", "pg_ts_template", "pg_type", "pg_user", "pg_views",
]

INFORMATION_SCHEMA_VIEWS = [
    "schemata", "tables", "columns", "views", "routines", "parameters",
    "sequences", "table_constraints", "key_column_usage",
    "referential_constraints", "check_constraints", "triggers",
    "element_types", "domains", "udt_privileges",
]


def test_fresh_catalog_oids_do_not_duplicate_metadata(live_server):
    admin = live_server.connect()
    database = "oid_" + uuid.uuid4().hex[:8]
    try:
        admin.execute(f"CREATE DATABASE {database}")
    finally:
        admin.close()

    with live_server.connect(database=database) as conn:
        conn.execute(
            "CREATE TABLE public.raw_orders "
            "(id INTEGER, name VARCHAR)"
        )
        conn.execute("CREATE SCHEMA dbt_test")
        columns = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'raw_orders' "
            "ORDER BY ordinal_position"
        ).fetchall()
        assert columns == [("id",), ("name",)]
        assert conn.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'dbt_test'"
        ).fetchone() == (0,)


@pytest.mark.parametrize("view", PG_CATALOG_VIEWS)
def test_pg_catalog_view_answers(live_server, view):
    with live_server.connect() as conn:
        rows = conn.execute(f"SELECT * FROM pg_catalog.{view} LIMIT 1").fetchall()
        assert isinstance(rows, list)


@pytest.mark.parametrize("view", INFORMATION_SCHEMA_VIEWS)
def test_information_schema_view_answers(live_server, view):
    with live_server.connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM information_schema.{view} LIMIT 1"
        ).fetchall()
        assert isinstance(rows, list)
