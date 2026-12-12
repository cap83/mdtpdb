"""End-to-end administrator walkthrough from the admin guide.

The test follows the documented order:

    bootstrap admin -> database -> two tables -> two users
    -> per-table SELECT grants -> role with a shared grant
    -> role membership -> access checks

It intentionally uses the same SQL shapes as doc/admin-guide.md.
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
    server = LiveServer(max_sessions=6)
    try:
        server.start()
        server.connect_admin().close()
        yield server
    finally:
        server.close()


def _connect_user(server, database, user, initial_password, new_password):
    conn = server.connect(
        database=database, user=user, password=initial_password
    )
    conn.execute(f"ALTER USER current_user WITH PASSWORD '{new_password}'")
    return conn


def test_admin_guide_walkthrough(live_server):
    suffix = uuid.uuid4().hex[:8]
    database = f"guide_{suffix}"
    alice = f"alice_{suffix}"
    bob = f"bob_{suffix}"
    role = f"analysts_{suffix}"
    initial = "initial1"
    alice_password = "AlicePass2!"
    bob_password = "BobPass2!"

    # 1. Bootstrap administrator: superuser by definition.
    admin = live_server.connect_admin()
    assert admin.execute("SELECT mdp_is_superuser()").fetchone() == (True,)

    # 2. Database and two ordinary tables.
    admin.execute(f"CREATE DATABASE {database}")
    admin.close()
    with live_server.connect(database=database) as db_admin:
        db_admin.execute(
            "CREATE TABLE public.orders AS "
            "SELECT * FROM (VALUES (1, 10.50), (2, 20.00)) AS t(id, amount)"
        )
        db_admin.execute(
            "CREATE TABLE public.customers AS "
            "SELECT * FROM (VALUES (1, 'Alice'), (2, 'Bob')) AS t(id, name)"
        )
        db_admin.execute(
            "CREATE TABLE public.reports AS "
            "SELECT * FROM (VALUES (1, 30.50)) AS t(id, total)"
        )

        # 3. Two ordinary, initially unprivileged users.
        alice_create = db_admin.execute(
            f"CREATE USER {alice} WITH PASSWORD '{initial}'"
        )
        assert alice_create.description in (None, [])
        bob_create = db_admin.execute(
            f"CREATE USER {bob} WITH PASSWORD '{initial}'"
        )
        assert bob_create.description in (None, [])

        # 4. SELECT grants on the first table to Alice, second to Bob.
        db_admin.execute(
            f"GRANT SELECT ON TABLE public.orders TO {alice}"
        )
        db_admin.execute(
            f"GRANT SELECT ON TABLE public.customers TO {bob}"
        )

        # 5. A non-login role with a shared SELECT grant.
        db_admin.execute(f"CREATE ROLE {role}")
        db_admin.execute(f"GRANT {role} TO {alice}")
        db_admin.execute(f"GRANT {role} TO {bob}")
        db_admin.execute(
            f"GRANT SELECT ON TABLE public.reports TO {role}"
        )

    # 6. Alice can read orders and reports, but not customers.
    with _connect_user(
        live_server, database, alice, initial, alice_password
    ) as conn:
        visible = conn.execute(
            "SELECT relname FROM pg_catalog.pg_class "
            "WHERE relname IN ('orders', 'customers', 'reports') ORDER BY 1"
        ).fetchall()
        assert visible == [("orders",), ("reports",)]
        assert conn.execute("SELECT id FROM public.orders ORDER BY id").fetchall() == [
            (1,),
            (2,),
        ]
        assert conn.execute("SELECT id FROM public.reports").fetchall() == [(1,)]
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("SELECT * FROM public.customers")
        assert exc.value.sqlstate == "42501"

    # 7. Bob can read customers and reports, but not orders.
    with _connect_user(
        live_server, database, bob, initial, bob_password
    ) as conn:
        visible = conn.execute(
            "SELECT relname FROM pg_catalog.pg_class "
            "WHERE relname IN ('orders', 'customers', 'reports') ORDER BY 1"
        ).fetchall()
        assert visible == [("customers",), ("reports",)]
        assert conn.execute("SELECT id FROM public.customers ORDER BY id").fetchall() == [
            (1,),
            (2,),
        ]
        assert conn.execute("SELECT id FROM public.reports").fetchall() == [(1,)]
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("SELECT * FROM public.orders")
        assert exc.value.sqlstate == "42501"

    # 8. Revoking the role removes the shared report grant on a new session.
    with live_server.connect(database=database) as db_admin:
        db_admin.execute(f"REVOKE {role} FROM {alice}")
    with _connect_user(
        live_server, database, alice, alice_password, alice_password
    ) as conn:
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("SELECT * FROM public.reports")
        assert exc.value.sqlstate == "42501"
