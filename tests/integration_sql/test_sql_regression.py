# SQL regression scenarios: run against a real server started from the test image.

import pytest

from conftest import USER_PASSWORD, connect, expect_sqlstate, new_user


pytestmark = pytest.mark.integration


def test_catalog_ctas_sql_features_and_cross_database(base_data):
    db = base_data["db"]
    other = base_data["other"]
    with connect(database=db) as conn:
        # CTE + window + QUALIFY (DuckDB extension through the rewriter).
        rows = conn.execute(
            "WITH ranked AS ("
            " SELECT order_id, amount, status,"
            " row_number() OVER (PARTITION BY status ORDER BY amount DESC) AS rn"
            " FROM sales.orders"
            ") "
            "SELECT order_id, status FROM ranked "
            "WHERE rn = 1 QUALIFY row_number() OVER (ORDER BY order_id) = 1"
        ).fetchall()
        assert rows == [(2, "paid")]

        # SEMI JOIN / ANTI JOIN.
        assert conn.execute(
            "SELECT count(*) FROM sales.orders o "
            "SEMI JOIN ops.tasks t USING (order_id)"
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT count(*) FROM sales.orders o "
            "ANTI JOIN ops.tasks t USING (order_id)"
        ).fetchone()[0] == 2

        # UNNEST and a DuckDB list/struct literal.
        assert conn.execute(
            "SELECT count(*) FROM (SELECT unnest([1, 2, 3]) AS x)"
        ).fetchone()[0] == 3
        assert conn.execute(
            "SELECT (SELECT sum(x) FROM unnest([1, 2, 3]) AS t(x))"
        ).fetchone()[0] == 6

        # PIVOT (DuckDB syntax).
        pivot = conn.execute(
            "SELECT * FROM (PIVOT sales.orders ON status "
            "USING sum(amount))"
        ).fetchone()
        assert pivot is not None

        # View and three-part names.
        assert conn.execute(
            "SELECT total FROM sales.order_totals WHERE status = 'paid'"
        ).fetchall() == [(30.0,)]
        assert conn.execute(
            f"SELECT count(*) FROM {db}.sales.orders"
        ).fetchone()[0] == 4

        # Cross-database join.
        joined = conn.execute(
            f"SELECT o.order_id, b.source "
            f"FROM {db}.sales.orders o "
            f"JOIN {other}.sales.orders b USING (order_id) "
            "ORDER BY 1"
        ).fetchall()
        assert joined == [(1, "beta"), (2, "beta")]

        # CTAS and DROP TABLE.
        conn.execute("CREATE TABLE sales.copy AS SELECT * FROM sales.orders")
        assert conn.execute("SELECT count(*) FROM sales.copy").fetchone()[0] == 4
        conn.execute("DROP TABLE sales.copy")
        expect_sqlstate(conn, "SELECT * FROM sales.copy", "42P01")

        # SHOW catalog. SHOW TABLES is scoped to the default schema.
        assert all(row[0] != "orders" for row in conn.execute("SHOW TABLES"))
        assert ("sales",) in conn.execute("SHOW SCHEMAS").fetchall()
        assert ("public",) in conn.execute("SHOW SCHEMAS").fetchall()


def test_comments_and_prepared_statements(base_data):
    db = base_data["db"]
    with connect(database=db) as conn:
        query = (
            "SELECT count(*) FROM sales.orders o\n"
            "SEMI JOIN ops.tasks t USING (order_id)--on ..."
        )
        for prepare in (False, True):
            assert conn.execute(query, prepare=prepare).fetchone()[0] == 2

        # A comment-only statement is accepted as an empty query.
        conn.execute("-- nothing to do")

        # Prepared CTAS describes correctly and then executes.
        conn.execute(
            "CREATE TABLE sales.prepared_copy AS "
            "SELECT order_id FROM sales.orders WHERE amount > 10",
            prepare=True,
        )
        assert conn.execute(
            "SELECT count(*) FROM sales.prepared_copy"
        ).fetchone()[0] == 3
        conn.execute("DROP TABLE sales.prepared_copy")


def test_table_and_view_permissions(base_data, admin):
    db = base_data["db"]
    user = new_user(admin, db, f"perm_{base_data['db']}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        expect_sqlstate(conn, "SELECT * FROM sales.orders", "42501")

    with connect(database=db) as conn:
        conn.execute(f"GRANT SELECT ON TABLE sales.orders TO {user}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        assert conn.execute("SELECT count(*) FROM sales.orders").fetchone()[0] == 4
    with connect(database=db) as conn:
        conn.execute(f"REVOKE SELECT ON TABLE sales.orders FROM {user}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        expect_sqlstate(conn, "SELECT * FROM sales.orders", "42501")

    # View grant alone must not bypass base-table permissions.
    with connect(database=db) as conn:
        conn.execute(
            f"GRANT SELECT ON VIEW sales.order_totals TO {user}"
        )
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        expect_sqlstate(conn, "SELECT * FROM sales.order_totals", "42501")

    with connect(database=db) as conn:
        conn.execute(f"GRANT SELECT ON TABLE sales.orders TO {user}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        assert conn.execute(
            "SELECT count(*) FROM sales.order_totals"
        ).fetchone()[0] == 3

    with connect(database=db) as conn:
        conn.execute(f"REVOKE SELECT ON TABLE sales.orders FROM {user}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        expect_sqlstate(conn, "SELECT * FROM sales.order_totals", "42501")


def test_cross_database_permissions(base_data, admin):
    db = base_data["db"]
    other = base_data["other"]
    user = new_user(admin, db, f"cross_{base_data['db']}")
    with connect(database=db) as conn:
        conn.execute(f"GRANT SELECT ON TABLE sales.orders TO {user}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        expect_sqlstate(
            conn,
            f"SELECT o.order_id FROM sales.orders o "
            f"JOIN {other}.sales.orders b USING (order_id)",
            "42501",
        )
    with connect(database=db) as conn:
        conn.execute(
            f"GRANT SELECT ON TABLE {other}.sales.orders TO {user}"
        )
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        assert conn.execute(
            f"SELECT count(*) FROM sales.orders o "
            f"JOIN {other}.sales.orders b USING (order_id)"
        ).fetchone()[0] == 2


def test_ddl_grants(base_data, admin):
    db = base_data["db"]
    user = new_user(admin, db, f"ddl_{base_data['db']}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        expect_sqlstate(
            conn,
            "CREATE TABLE sales.ddl_test AS SELECT 1 AS id",
            "42501",
        )
    with connect(database=db) as conn:
        conn.execute(f"GRANT CREATE ON SCHEMA sales TO {user}")
        conn.execute(f"GRANT SELECT ON TABLE sales.orders TO {user}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        conn.execute(
            "CREATE TABLE sales.ddl_test AS "
            "SELECT order_id FROM sales.orders LIMIT 2"
        )
        expect_sqlstate(conn, "DROP TABLE sales.ddl_test", "42501")
    with connect(database=db) as conn:
        conn.execute(f"GRANT DELETE ON TABLE sales.ddl_test TO {user}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        conn.execute("DROP TABLE sales.ddl_test")
    with connect(database=db) as conn:
        conn.execute(f"REVOKE CREATE ON SCHEMA sales FROM {user}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        expect_sqlstate(
            conn,
            "CREATE TABLE sales.ddl_test2 AS SELECT 1 AS id",
            "42501",
        )


def test_roles_inheritance_defaults_and_system_views(base_data, admin):
    db = base_data["db"]
    user = new_user(admin, db, f"role_{base_data['db']}")
    role = f"r_{base_data['db']}"
    with connect(database=db) as conn:
        conn.execute(f"CREATE ROLE {role}")
        conn.execute(f"GRANT {role} TO {user}")
        conn.execute(
            f"GRANT SELECT ON TABLE sales.orders TO {role}"
        )
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        assert conn.execute("SELECT count(*) FROM sales.orders").fetchone()[0] == 4
        expect_sqlstate(conn, "SELECT * FROM mdtpdb.roles", "42501")
    with connect(database=db) as conn:
        rows = conn.execute(
            "SELECT role_name, member_name FROM mdtpdb.roles "
            f"WHERE role_name = '{role}'"
        ).fetchall()
        assert rows == [(role, user)]
        grants = conn.execute(
            "SELECT grantee, grantee_type, privilege FROM mdtpdb.privileges "
            f"WHERE grantee_type = 'role' AND grantee = '{role}'"
        ).fetchall()
        assert grants == [(role, "role", "SELECT")]

    # Default privilege granted to a role is inherited by its member.
    with connect(database=db) as conn:
        conn.execute(
            "SELECT mdtpdb_alter_default_privileges("
            f"'GRANT','TABLES','SELECT','{role}','admin','public')"
        )
        conn.execute(
            "CREATE TABLE public.role_default AS "
            "SELECT order_id FROM sales.orders LIMIT 2"
        )
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.role_default"
        ).fetchone()[0] == 2

    with connect(database=db) as conn:
        conn.execute(
            "SELECT mdtpdb_alter_default_privileges("
            f"'REVOKE','TABLES','SELECT','{role}','admin','public')"
        )
        conn.execute(
            "CREATE TABLE public.role_default2 AS "
            "SELECT order_id FROM sales.orders LIMIT 2"
        )
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        expect_sqlstate(conn, "SELECT * FROM public.role_default2", "42501")
        assert conn.execute(
            "SELECT count(*) FROM public.role_default"
        ).fetchone()[0] == 2

    with connect(database=db) as conn:
        conn.execute(f"REVOKE {role} FROM {user}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        expect_sqlstate(conn, "SELECT * FROM sales.orders", "42501")

    with connect(database=db) as conn:
        conn.execute(f"DROP ROLE {role}")
        remaining = conn.execute(
            f"SELECT count(*) FROM mdtpdb.roles WHERE role_name = '{role}'"
        ).fetchone()[0]
    assert remaining == 0


def test_role_commands_are_superuser_only(base_data, admin):
    db = base_data["db"]
    user = new_user(admin, db, f"nosuper_{base_data['db']}")
    with connect(database=db, user=user, password=USER_PASSWORD) as conn:
        expect_sqlstate(conn, "CREATE ROLE evil", "42501")
        expect_sqlstate(
            conn, f"GRANT {user} TO {user}", "42501"
        )
        expect_sqlstate(conn, "DROP ROLE missing", "42501")
