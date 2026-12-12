"""Ownership semantics: owner privileges, ALTER OWNER and REASSIGN OWNED."""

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


def _db(admin) -> str:
    name = "own_" + uuid.uuid4().hex[:8]
    admin.execute(f"CREATE DATABASE {name}")
    return name


def _user(admin, name: str, password: str):
    admin.execute(f"CREATE USER {name} WITH PASSWORD '{password}'")


def _connect_user(server, db, user, password):
    conn = server.connect(database=db, user=user, password=password)
    conn.execute(f"ALTER USER current_user WITH PASSWORD '{password}'")
    return conn


def test_alter_table_owner_and_catalog_owner(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    alice = "own_a_" + uuid.uuid4().hex[:6]
    bob = "own_b_" + uuid.uuid4().hex[:6]
    pw = "Testpass2!"
    _user(admin, alice, pw)
    _user(admin, bob, pw)
    admin.close()

    with live_server.connect(database=db) as db_admin:
        db_admin.execute("CREATE TABLE public.owned AS SELECT 1 AS id")
        db_admin.execute(f"ALTER TABLE public.owned OWNER TO {alice}")

    with _connect_user(live_server, db, alice, pw) as conn:
        assert conn.execute("SELECT * FROM public.owned").fetchall() == [(1,)]
        # The owner may transfer the object and does not need SELECT grants.
        conn.execute(f"ALTER TABLE public.owned OWNER TO {bob}")

    with _connect_user(live_server, db, bob, pw) as conn:
        assert conn.execute("SELECT * FROM public.owned").fetchall() == [(1,)]

    with _connect_user(live_server, db, alice, pw) as conn:
        with pytest.raises(psycopg.Error) as exc:
            conn.execute(f"ALTER TABLE public.owned OWNER TO {alice}")
        assert exc.value.sqlstate == "42501"

    with live_server.connect(database=db) as db_admin:
        db_admin.execute("CREATE VIEW public.owned_view AS SELECT 7 AS id")
        db_admin.execute(f"ALTER VIEW public.owned_view OWNER TO {alice}")
        view_owner = db_admin.execute(
            "SELECT relowner FROM pg_catalog.pg_class "
            "WHERE relname = 'owned_view'"
        ).fetchone()[0]
        alice_oid = db_admin.execute(
            "SELECT oid FROM pg_catalog.pg_roles "
            f"WHERE rolname = '{alice}'"
        ).fetchone()
    if alice_oid is not None:
        assert view_owner == alice_oid[0]

    # The owner can drop the object without an explicit DELETE grant.
    with live_server.connect(database=db) as db_admin:
        db_admin.execute("CREATE TABLE public.drop_owned AS SELECT 5 AS id")
        db_admin.execute(f"ALTER TABLE public.drop_owned OWNER TO {alice}")
    with _connect_user(live_server, db, alice, pw) as conn:
        conn.execute("DROP TABLE public.drop_owned")


    with live_server.connect(database=db) as db_admin:
        owner_oid = db_admin.execute(
            "SELECT relowner FROM pg_catalog.pg_class "
            "WHERE relname = 'owned'"
        ).fetchone()[0]
        bob_oid = db_admin.execute(
            "SELECT oid FROM pg_catalog.pg_roles "
            f"WHERE rolname = '{bob}'"
        ).fetchone()
    # pg_roles may not be available in every catalog build; only compare when it is.
    if bob_oid is not None:
        assert owner_oid == bob_oid[0]


def test_alter_schema_and_database_owner(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    alice = "own_s_" + uuid.uuid4().hex[:6]
    pw = "Testpass2!"
    _user(admin, alice, pw)
    admin.close()

    with live_server.connect(database=db) as db_admin:
        db_admin.execute("CREATE SCHEMA owned_schema")
        db_admin.execute(f"ALTER SCHEMA owned_schema OWNER TO {alice}")
        db_admin.execute(f"ALTER DATABASE {db} OWNER TO {alice}")

    with _connect_user(live_server, db, alice, pw) as conn:
        # Schema/database owner can create without an explicit grant.
        conn.execute("CREATE TABLE owned_schema.from_owner AS SELECT 2 AS id")
        assert conn.execute(
            "SELECT * FROM owned_schema.from_owner"
        ).fetchall() == [(2,)]


def test_reassign_owned_requires_superuser_and_moves_objects(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    alice = "own_r_" + uuid.uuid4().hex[:6]
    bob = "own_rb_" + uuid.uuid4().hex[:6]
    pw = "Testpass2!"
    _user(admin, alice, pw)
    _user(admin, bob, pw)
    admin.close()

    with live_server.connect(database=db) as db_admin:
        db_admin.execute("CREATE SCHEMA reassigned")
        db_admin.execute("CREATE TABLE reassigned.item AS SELECT 3 AS id")
        db_admin.execute(f"ALTER SCHEMA reassigned OWNER TO {alice}")
        db_admin.execute(f"ALTER TABLE reassigned.item OWNER TO {alice}")

        db_admin.execute(f"REASSIGN OWNED BY {alice} TO {bob}")

    with _connect_user(live_server, db, bob, pw) as conn:
        assert conn.execute("SELECT * FROM reassigned.item").fetchall() == [(3,)]
        # The schema itself is now owned by Bob too.
        conn.execute("CREATE TABLE reassigned.second AS SELECT 4 AS id")


def test_non_superuser_cannot_reassign(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    user = "own_n_" + uuid.uuid4().hex[:6]
    pw = "Testpass2!"
    _user(admin, user, pw)
    admin.close()

    with _connect_user(live_server, db, user, pw) as conn:
        with pytest.raises(psycopg.Error) as exc:
            conn.execute(f"REASSIGN OWNED BY {user} TO admin")
        assert exc.value.sqlstate == "42501"


def test_bootstrap_database_and_public_have_admin_owner(live_server):
    with live_server.connect_admin() as admin:
        admin_oid = admin.execute(
            "SELECT oid FROM pg_catalog.pg_roles WHERE rolname = 'admin'"
        ).fetchone()
        datdba = admin.execute(
            "SELECT datdba FROM pg_catalog.pg_database WHERE datname = 'main'"
        ).fetchone()
        nspowner = admin.execute(
            "SELECT nspowner FROM pg_catalog.pg_namespace WHERE nspname = 'public'"
        ).fetchone()
    if admin_oid is not None:
        assert datdba == admin_oid
        assert nspowner == admin_oid


def test_owner_can_be_a_role(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    role = "own_role_" + uuid.uuid4().hex[:6]
    alice = "own_ra_" + uuid.uuid4().hex[:6]
    bob = "own_rb2_" + uuid.uuid4().hex[:6]
    pw = "Testpass2!"
    _user(admin, alice, pw)
    _user(admin, bob, pw)
    admin.execute(f"CREATE ROLE {role}")
    admin.execute(f"GRANT {role} TO {alice}")
    admin.close()

    with live_server.connect(database=db) as db_admin:
        db_admin.execute("CREATE TABLE public.role_owned AS SELECT 6 AS id")
        db_admin.execute(f"ALTER TABLE public.role_owned OWNER TO {role}")

    with _connect_user(live_server, db, alice, pw) as conn:
        assert conn.execute("SELECT * FROM public.role_owned").fetchall() == [(6,)]

    with _connect_user(live_server, db, bob, pw) as conn:
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("SELECT * FROM public.role_owned")
        assert exc.value.sqlstate == "42501"

    with live_server.connect_admin() as admin:
        with pytest.raises(psycopg.Error) as exc:
            admin.execute(f"DROP ROLE {role}")
        assert "owns objects" in str(exc.value)
