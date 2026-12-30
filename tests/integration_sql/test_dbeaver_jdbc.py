"""DBeaver/JDBC-style handshake and metadata queries against a real server."""

from __future__ import annotations

import datetime
import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

from mdtpdb.system_views.registry import SYSTEM_VIEW_NAMES

from live_server import ADMIN_PASSWORD, INITIAL_PASSWORD, LiveServer

pytestmark = pytest.mark.integration


@pytest.fixture
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=4)
    try:
        server.start()
        yield server
    finally:
        server.close()


def _admin(server):
    conn = server.connect_admin()
    conn.autocommit = True
    return conn


def _new_database(conn) -> str:
    name = f"dbeaver_{uuid.uuid4().hex[:10]}"
    conn.execute(f"CREATE DATABASE {name}")
    return name


def test_dbeaver_startup_and_settings(live_server):
    admin = _admin(live_server)
    db = _new_database(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        # JDBC startup / session discovery.
        assert conn.execute("SELECT current_schema()").fetchone()[0] == "public"
        assert conn.execute("SELECT current_database()").fetchone()[0] == db
        assert conn.execute("SELECT current_user").fetchone()[0] == "admin"
        assert conn.execute("SELECT version()").fetchone()[0]

        # DBeaver issues these as session setup; they must be harmless.
        for setting in (
            "SET application_name = 'DBeaver'",
            "SET extra_float_digits = 3",
            "SET statement_timeout = 0",
            "SET search_path = public",
            "SET client_encoding = 'UTF8'",
            "SET TIME ZONE = 'UTC'",
        ):
            conn.execute(setting)

        # DBeaver toggles transactions around metadata reads.  Transactions
        # are no-ops, but the command status must match PostgreSQL.
        begin = conn.execute("BEGIN")
        assert begin.statusmessage == "BEGIN"
        begin.close()
        commit = conn.execute("COMMIT")
        assert commit.statusmessage == "COMMIT"
        commit.close()

        # PostgreSQL/JDBC metadata helpers used by the SQL editor.
        keywords = conn.execute(
            "SELECT word FROM pg_catalog.pg_get_keywords() LIMIT 3"
        )
        # The JDBC driver only needs a valid, typed result here; the current
        # emulation intentionally returns no rows.
        assert keywords.description
        rows = conn.execute(
            "SHOW standard_conforming_strings"
        ).fetchall()
        assert rows


def test_dbeaver_catalog_metadata_queries(live_server):
    admin = _admin(live_server)
    db = _new_database(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.dbeaver_table AS "
            "SELECT * FROM (VALUES (1, 'a'), (2, 'b')) AS t(id, name)"
        )

        # Connection-level catalog queries.
        assert conn.execute(
            "SELECT nspname FROM pg_catalog.pg_namespace "
            "WHERE nspname IN ('public', 'pg_catalog') ORDER BY nspname"
        ).fetchall()

        classes = conn.execute(
            "SELECT relname, relkind FROM pg_catalog.pg_class "
            "WHERE relname = 'dbeaver_table'"
        ).fetchall()
        assert classes == [("dbeaver_table", "r")]

        system_views = conn.execute(
            "SELECT c.relname FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'mdp' AND c.relkind = 'v' "
            "ORDER BY c.relname"
        ).fetchall()
        assert {row[0] for row in system_views} == SYSTEM_VIEW_NAMES
        information_schema_views = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'mdp' AND table_type = 'VIEW'"
        ).fetchall()
        assert {row[0] for row in information_schema_views} == SYSTEM_VIEW_NAMES
        information_schema_viewdefs = conn.execute(
            "SELECT table_name FROM information_schema.views "
            "WHERE table_schema = 'mdp'"
        ).fetchall()
        assert {row[0] for row in information_schema_viewdefs} == SYSTEM_VIEW_NAMES
        pg_views = conn.execute(
            "SELECT viewname FROM pg_catalog.pg_views "
            "WHERE schemaname = 'mdp'"
        ).fetchall()
        assert {row[0] for row in pg_views} == SYSTEM_VIEW_NAMES
        session_columns = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'mdp' AND table_name = 'sessions'"
        ).fetchall()
        assert "session_id" in {row[0] for row in session_columns}

        attributes = conn.execute(
            "SELECT attname FROM pg_catalog.pg_attribute "
            "WHERE attrelid = 'public.dbeaver_table'::regclass "
            "ORDER BY attnum"
        ).fetchall()
        assert [row[0] for row in attributes] == ["id", "name"]

        tables = conn.execute(
            "SELECT table_schema, table_name, table_type "
            "FROM information_schema.tables "
            "WHERE table_name = 'dbeaver_table'"
        ).fetchall()
        assert tables == [("public", "dbeaver_table", "BASE TABLE")]

        settings = conn.execute(
            "SELECT name, setting FROM pg_catalog.pg_settings "
            "WHERE name IN ('application_name', 'search_path') "
            "ORDER BY name"
        ).fetchall()
        assert settings

        # DBeaver issues this unqualified lookup during connect. It must not
        # fall through to the host as public.pg_settings.
        reset = conn.execute(
            "SELECT reset_val FROM pg_settings WHERE name = 'search_path'"
        ).fetchall()
        assert reset == [("public",)]

        # Unknown catalog relations must not leak a host-level error.
        for sql in (
            "SELECT * FROM pg_catalog.pg_type LIMIT 1",
            "SELECT * FROM pg_catalog.pg_index LIMIT 1",
            "SELECT * FROM pg_catalog.pg_constraint LIMIT 1",
            "SELECT * FROM pg_catalog.pg_proc LIMIT 1",
            "SELECT * FROM pg_catalog.pg_description LIMIT 1",
            "SELECT * FROM pg_catalog.pg_enum LIMIT 1",
            "SELECT * FROM pg_catalog.pg_roles LIMIT 1",
            "SELECT * FROM information_schema.columns LIMIT 1",
            "SELECT * FROM information_schema.views LIMIT 1",
            "SELECT * FROM information_schema.schemata LIMIT 1",
            "SELECT * FROM information_schema.routines LIMIT 1",
            "SELECT * FROM information_schema.parameters LIMIT 1",
        ):
            assert conn.execute(sql).fetchall() is not None
        assert conn.execute(
            "SELECT setting FROM pg_catalog.pg_settings "
            "WHERE name = 'search_path'"
        ).fetchone() is not None
        assert conn.execute(
            "SELECT oid, relname FROM pg_catalog.pg_does_not_exist"
        ).fetchall() == []


def test_session_recovers_after_normal_error(live_server):
    admin = _admin(live_server)
    db = _new_database(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        with pytest.raises(psycopg.Error):
            conn.execute("SELECT * FROM public.no_such_table")
        assert conn.execute("SELECT 42 AS after_error").fetchone() == (42,)


def test_dbeaver_leading_comments_are_ignored_by_describe(live_server):
    admin = _admin(live_server)
    db = _new_database(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        # DBeaver splits Ctrl+A scripts into statements but keeps leading
        # comments; Describe must classify the real leading keyword.
        assert conn.execute(
            "-- smoke test\nSELECT 42 AS answer"
        ).fetchone() == (42,)
        conn.execute(
            "-- temporary table\nCREATE TEMP TABLE commented_demo "
            "(id INTEGER, name VARCHAR)"
        )
        inserted = conn.execute(
            "-- insert rows\nINSERT INTO commented_demo VALUES (1, 'a')"
        )
        assert inserted.fetchall() == []
        assert conn.execute(
            "-- select rows\nSELECT id, name FROM commented_demo"
        ).fetchall() == [(1, "a")]


def test_dbeaver_plain_dml_has_no_result_set(live_server):
    admin = _admin(live_server)
    db = _new_database(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute("CREATE TEMP TABLE dml_demo (id INTEGER, name VARCHAR)")
        inserted = conn.execute(
            "INSERT INTO dml_demo VALUES (1, 'a'), (2, 'b')"
        )
        assert inserted.description in (None, [])
        assert inserted.fetchall() == []
        assert conn.execute("SELECT count(*) FROM dml_demo").fetchone()[0] == 2


def test_dbeaver_catalog_as_limited_user(live_server):
    admin = _admin(live_server)
    db = _new_database(admin)
    username = "dbeaver_limited_" + uuid.uuid4().hex[:8]
    admin.execute(f"CREATE USER {username} WITH PASSWORD 'Testpass2!'")
    admin.close()
    with live_server.connect(database=db) as db_admin:
        db_admin.execute(
            "CREATE TABLE public.limited_visible AS SELECT 1 AS id"
        )
        db_admin.execute(
            "CREATE TABLE public.limited_hidden AS SELECT 1 AS secret"
        )
        db_admin.execute(
            f"GRANT SELECT ON public.limited_visible TO {username}"
        )

    with live_server.connect(
        database=db, user=username, password="Testpass2!"
    ) as conn:
        assert conn.execute("SELECT current_user").fetchone()[0] == username
        assert conn.execute(
            "SELECT reset_val FROM pg_settings WHERE name = 'search_path'"
        ).fetchone() == ("public",)
        assert conn.execute(
            "SELECT count(*) FROM pg_catalog.pg_class"
        ).fetchone()[0] > 0
        assert conn.execute(
            "SELECT count(*) FROM pg_catalog.pg_namespace"
        ).fetchone()[0] > 0
        assert conn.execute(
            "SELECT count(*) FROM information_schema.tables"
        ).fetchone()[0] > 0
        assert conn.execute(
            "SELECT count(*) FROM pg_catalog.pg_attribute"
        ).fetchone()[0] > 0
        assert conn.execute(
            "SELECT count(*) FROM pg_catalog.pg_class "
            "WHERE relname = 'limited_visible'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT count(*) FROM pg_catalog.pg_class "
            "WHERE relname = 'limited_hidden'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_name = 'limited_hidden'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM pg_catalog.pg_attribute "
            "WHERE attrelid = ("
            "SELECT oid FROM pg_catalog.pg_class "
            "WHERE relname = 'limited_hidden'"
            ")"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'limited_hidden'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT oid, relname FROM pg_catalog.pg_does_not_exist"
        ).fetchall() == []


def test_dbeaver_extended_protocol_and_column_metadata(live_server):
    admin = _admin(live_server)
    db = _new_database(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.dbeaver_types AS "
            "SELECT 1::INTEGER AS id, 'x'::VARCHAR AS name, "
            "DATE '2026-01-02' AS day"
        )

        # Describe/execute path used by prepared JDBC statements.
        cursor = conn.execute(
            "SELECT id, name, day FROM public.dbeaver_types WHERE id = 1",
            prepare=True,
        )
        assert [column.name for column in cursor.description] == [
            "id",
            "name",
            "day",
        ]
        assert cursor.fetchall() == [
            (1, "x", datetime.date(2026, 1, 2))
        ]

        # Zero-row describe: DBeaver uses this to build result tabs.
        cursor = conn.execute(
            "SELECT * FROM public.dbeaver_types LIMIT 0"
        )
        assert [column.name for column in cursor.description] == [
            "id",
            "name",
            "day",
        ]
        assert cursor.fetchall() == []

        # The editor's rollback on a failed statement must not poison the
        # connection; a following query must still work.
        with pytest.raises(psycopg.Error):
            conn.execute("SELECT * FROM public.missing_table")
        assert conn.execute("SELECT 42").fetchone()[0] == 42


def test_dbeaver_view_definition_and_columns(live_server):
    admin = _admin(live_server)
    db = _new_database(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.nation AS "
            "SELECT 1::INTEGER AS id, 'x'::VARCHAR AS name"
        )
        conn.execute(
            "CREATE VIEW public.v_nation AS SELECT * FROM public.nation"
        )

        oid = conn.execute(
            "SELECT oid FROM pg_catalog.pg_class WHERE relname = 'v_nation'"
        ).fetchone()[0]
        definition = conn.execute(
            f"SELECT pg_catalog.pg_get_viewdef({oid}, true)"
        ).fetchone()[0]
        assert "nation" in definition.lower()

        by_name = conn.execute(
            "SELECT pg_catalog.pg_get_viewdef("
            "'public.v_nation'::regclass, true)"
        ).fetchone()[0]
        assert "nation" in by_name.lower()

        columns = conn.execute(
            "SELECT column_name, data_type "
            "FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'v_nation' "
            "ORDER BY ordinal_position"
        ).fetchall()
        assert [row[0] for row in columns] == ["id", "name"]
        assert [row[1].lower() for row in columns] == [
            "integer",
            "text",
        ]

        attributes = conn.execute(
            "SELECT attname FROM pg_catalog.pg_attribute "
            "WHERE attrelid = ("
            "SELECT oid FROM pg_catalog.pg_class WHERE relname = 'v_nation'"
            ") ORDER BY attnum"
        ).fetchall()
        assert [row[0] for row in attributes] == ["id", "name"]


def test_dbeaver_interval_type_info(live_server):
    admin = _admin(live_server)
    admin.close()

    query = (
        "SELECT n.nspname = ANY(current_schemas(true)), "
        "n.nspname, t.typname "
        "FROM pg_catalog.pg_type t "
        "JOIN pg_catalog.pg_namespace n ON t.typnamespace = n.oid "
        "WHERE t.oid = %s"
    )
    with live_server.connect() as conn:
        assert conn.execute(query, (1186,)).fetchall() == [
            (True, "pg_catalog", "interval")
        ]
        assert conn.execute(
            "SELECT n.nspname = ANY(current_schemas(true)), "
            "n.nspname, t.typname "
            "FROM pg_catalog.pg_type t "
            "JOIN pg_catalog.pg_namespace n ON t.typnamespace = n.oid "
            "WHERE t.oid = 1186"
        ).fetchall() == [(True, "pg_catalog", "interval")]
        assert conn.execute(query, (1266,)).fetchall() == [
            (True, "pg_catalog", "timetz")
        ]
        assert conn.execute(query, (2950,)).fetchall() == [
            (True, "pg_catalog", "uuid")
        ]
        assert conn.execute(query, (1562,)).fetchall() == [
            (True, "pg_catalog", "varbit")
        ]


def test_dbeaver_mdp_type_info(live_server):
    admin = _admin(live_server)
    admin.close()
    query = (
        "SELECT n.nspname, t.typname "
        "FROM pg_catalog.pg_type t "
        "JOIN pg_catalog.pg_namespace n ON t.typnamespace = n.oid "
        "WHERE t.oid = %s"
    )
    expected = {
        1_900_000_011: "uint16",
        1_900_000_013: "time_ns",
        1_900_000_015: "timestamp_ns",
        1_900_000_017: "bignum",
        1_900_000_019: "union",
        1_900_000_021: "geometry",
        1_900_000_023: "variant",
    }
    with live_server.connect() as conn:
        for oid, name in expected.items():
            assert conn.execute(query, (oid,)).fetchall() == [
                ("mdp", name)
            ]


def test_pgjdbc_qualified_operator_type_lookup(live_server):
    admin = _admin(live_server)
    name = f"enum_operator_{uuid.uuid4().hex[:8]}"
    try:
        admin.execute(f"CREATE TYPE {name} AS ENUM ('a', 'b')")
        oid = admin.execute(
            "SELECT oid FROM pg_catalog.pg_type WHERE typname = %s",
            (name,),
        ).fetchone()[0]

        with live_server.connect() as conn:
            assert conn.execute(
                "SELECT pg_type.oid, typname FROM pg_catalog.pg_type "
                "WHERE typname OPERATOR(pg_catalog.=) %s",
                (name,),
            ).fetchall() == [(oid, name)]
            assert conn.execute(
                "SELECT pg_catalog.pg_type_is_visible(t.oid), "
                "n.nspname, t.typname FROM pg_catalog.pg_type t "
                "JOIN pg_catalog.pg_namespace n ON t.typnamespace = n.oid "
                "WHERE t.oid OPERATOR(pg_catalog.=) %s",
                (oid,),
            ).fetchall() == [(True, "mdp", name)]
            assert conn.execute(
                "SELECT typinput OPERATOR(pg_catalog.=) "
                "'pg_catalog.array_in'::regproc AS is_array, "
                "typtype, typname, pg_type.oid FROM pg_catalog.pg_type "
                "WHERE pg_type.oid OPERATOR(pg_catalog.=) %s "
                "ORDER BY pg_catalog.pg_type_is_visible(pg_type.oid) DESC, "
                "pg_type.oid DESC",
                (oid,),
            ).fetchall() == [(False, "e", name, oid)]
    finally:
        try:
            admin.execute(f"DROP TYPE IF EXISTS {name}")
        except Exception:
            pass
        admin.close()


def test_bootstrap_password_change_allows_dbeaver_editor(monkeypatch):
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    monkeypatch.setenv("MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE", "1")
    server = LiveServer(max_sessions=2)
    try:
        server.start()
        with server.connect(password=INITIAL_PASSWORD) as conn:
            # DBeaver connection handshake and metadata reads must work.
            assert conn.execute("SELECT 1").fetchone()[0] == 1
            assert conn.execute("SELECT current_schema()").fetchone()[0] == "public"
            assert conn.execute("SELECT current_user").fetchone()[0] == "admin"
            assert conn.execute(
                "SELECT nspname FROM pg_catalog.pg_namespace LIMIT 1"
            ).fetchall()
            conn.execute("SET application_name = 'DBeaver'")
            conn.execute("BEGIN")
            conn.execute("COMMIT")

            # User data stays locked until the password is changed.
            with pytest.raises(psycopg.Error) as exc:
                conn.execute("SELECT * FROM public.secret")
            assert exc.value.sqlstate == "28000"

            conn.execute(
                "ALTER USER current_user WITH PASSWORD 'changed-password'"
            )
            assert conn.execute("SELECT 1").fetchone()[0] == 1
    finally:
        server.close()


_DBEAVER_MDP_FUNCTIONS = {
    "mdp_version",
    "mdp_duckdb_version",
    "mdp_session_id",
    "mdp_current_user",
    "mdp_current_database",
    "mdp_current_schema",
    "mdp_uptime_seconds",
    "mdp_catalog_version",
    "mdp_refresh_metadata",
    "mdp_is_superuser",
    "mdp_alter_default_privileges",
    "mdp_import_duckdb",
    "mdp_backup_metadata",
    "mdp_full_backup",
    "mdp_replication_status",
    "mdp_promote_replica",
    "mdp_query",
    "mdp_cancel",
    "mdp_cancel_dml",
    "mdp_kill",
    "mdp_dml_wal_reset",
    "mdp_compact",
    "mdp_set_setting",
    "mdp_get_setting",
    "mdp_get_ddl",
    "mdp_script_ddl",
}


def test_dbeaver_function_list_for_mdp(live_server):
    if os.environ.get("MDTPDB_TEST_RIFFQ_FUNCTIONS") != "1":
        pytest.skip("requires riffq build with pg_proc mdp function rows")
    admin = live_server.connect_admin()
    admin.close()
    with live_server.connect() as conn:
        mdp_oid = conn.execute(
            "SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'mdp'"
        ).fetchone()[0]
        query = (
            "SELECT p.oid as poid,p.*,"
            " pg_catalog.pg_get_expr(p.proargdefaults, 0) as arg_defaults,"
            " d.description\n"
            "FROM pg_catalog.pg_proc p\n"
            "LEFT OUTER JOIN pg_catalog.pg_description d "
            "ON d.objoid=p.oid and d.classoid='pg_proc'::regclass "
            "AND d.objsubid = 0\n"
            "WHERE p.pronamespace=%s ORDER BY p.proname"
        )
        cursor = conn.execute(query, (mdp_oid,))
        names = [item.name for item in cursor.description]
        rows = cursor.fetchall()
        name_index = names.index("proname")
        assert {row[name_index] for row in rows} == _DBEAVER_MDP_FUNCTIONS
