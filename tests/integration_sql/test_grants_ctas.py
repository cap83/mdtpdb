"""Grant coverage for catalog CTAS and table reads.

The environment-provisioned bootstrap user is always a superuser. A named
non-superuser is deny-by-default, even for the public schema.
"""

from __future__ import annotations

import os

import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import LiveServer

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=4)
    try:
        server.start()
        server.connect_admin().close()
        yield server
    finally:
        server.close()


def _new_database(admin) -> str:
    name = "grants_" + uuid.uuid4().hex[:10]
    admin.execute(f"CREATE DATABASE {name}")
    return name


def test_ctas_requires_create_on_schema(live_server):
    admin = live_server.connect_admin()
    db = _new_database(admin)
    user = "ctas_user_" + uuid.uuid4().hex[:8]
    password = "Testpass2!"
    admin.execute(f"CREATE USER {user} WITH PASSWORD '{password}'")
    admin.close()

    with live_server.connect(database=db, user=user, password=password) as conn:
        # Registering the first-login password is allowed before data access.
        conn.execute(f"ALTER USER current_user WITH PASSWORD '{password}'")
        assert conn.execute("SELECT mdp_is_superuser()").fetchone() == (False,)
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("CREATE TABLE public.ctas_denied AS SELECT 1 AS id")
        assert exc.value.sqlstate == "42501"

    with live_server.connect(database=db) as db_admin:
        db_admin.execute(
            f"GRANT CREATE ON SCHEMA public TO {user}"
        )

    with live_server.connect(database=db, user=user, password=password) as conn:
        conn.execute("CREATE TABLE public.ctas_allowed AS SELECT 1 AS id")
        assert conn.execute(
            "SELECT id FROM public.ctas_allowed"
        ).fetchall() == [(1,)]
        conn.execute("DROP TABLE public.ctas_allowed")


def test_create_user_has_no_result_set(live_server):
    admin = live_server.connect_admin()
    user = "created_user_" + uuid.uuid4().hex[:8]
    result = admin.execute(
        f"CREATE USER {user} WITH PASSWORD 'initial1'"
    )
    assert result.description in (None, [])
    assert result.fetchall() == []
    admin.close()


def test_create_user_rejects_short_password(live_server):
    admin = live_server.connect_admin()
    user = "short_user_" + uuid.uuid4().hex[:8]
    with pytest.raises(psycopg.Error) as exc:
        admin.execute(f"CREATE USER {user} WITH PASSWORD 'initial'")
    assert exc.value.sqlstate == "22023"
    admin.close()


def test_table_select_requires_table_grant(live_server):
    admin = live_server.connect_admin()
    db = _new_database(admin)
    user = "select_user_" + uuid.uuid4().hex[:8]
    password = "Testpass2!"
    admin.execute(f"CREATE USER {user} WITH PASSWORD '{password}'")
    admin.close()

    with live_server.connect(database=db) as db_admin:
        db_admin.execute(
            "CREATE TABLE public.select_granted AS SELECT 7 AS id"
        )

    with live_server.connect(database=db, user=user, password=password) as conn:
        conn.execute(f"ALTER USER current_user WITH PASSWORD '{password}'")
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("SELECT * FROM public.select_granted")
        assert exc.value.sqlstate == "42501"

    with live_server.connect(database=db) as db_admin:
        db_admin.execute(
            f"GRANT SELECT ON public.select_granted TO {user}"
        )

    with live_server.connect(database=db, user=user, password=password) as conn:
        assert conn.execute(
            "SELECT id FROM public.select_granted"
        ).fetchall() == [(7,)]
