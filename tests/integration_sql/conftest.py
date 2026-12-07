import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

pytestmark = pytest.mark.integration


def pytest_collection_modifyitems(config, items):
    """Integration tests need an explicit running-server opt-in."""
    if os.environ.get("MDTPDB_TEST_RUN") == "1":
        return
    skip = pytest.mark.skip(
        reason="set MDTPDB_TEST_RUN=1 and start a server to run SQL regression"
    )
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)

HOST = os.environ.get("MDTPDB_TEST_HOST", "127.0.0.1")
PORT = int(os.environ.get("MDTPDB_TEST_PORT", "55460"))
ADMIN_USER = os.environ.get("MDTPDB_TEST_ADMIN_USER", "admin")
ADMIN_INITIAL = os.environ.get("MDTPDB_TEST_ADMIN_INITIAL_PASSWORD", "secret")
ADMIN_PASSWORD = os.environ.get("MDTPDB_TEST_ADMIN_PASSWORD", "secret123")
TEST_DATABASE = os.environ.get("MDTPDB_TEST_DATABASE", "main")
INITIAL_USER_PASSWORD = "Testpass1!"
USER_PASSWORD = "Testpass2!"


def connect(database=TEST_DATABASE, user=ADMIN_USER, password=ADMIN_PASSWORD):
    return psycopg.connect(
        f"postgresql://{user}:{password}@{HOST}:{PORT}/{database}"
        "?sslmode=disable",
        connect_timeout=20,
        autocommit=True,
    )


@pytest.fixture(scope="session")
def admin():
    # A freshly bootstrapped server requires a first-login password change.
    try:
        conn = connect(password=ADMIN_PASSWORD)
    except psycopg.OperationalError:
        conn = connect(password=ADMIN_INITIAL)
        conn.execute(f"ALTER USER current_user WITH PASSWORD '{ADMIN_PASSWORD}'")
        conn.close()
        conn = connect(password=ADMIN_PASSWORD)
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def prefix():
    return "sqltest_" + uuid.uuid4().hex[:10]


def new_database(admin, name):
    admin.execute(f"CREATE DATABASE {name}")
    return name


def new_user(admin, database, name):
    admin.execute(
        f"CREATE USER {name} WITH PASSWORD '{INITIAL_USER_PASSWORD}'"
    )
    with connect(database=database, user=name, password=INITIAL_USER_PASSWORD) as conn:
        conn.execute(
            f"ALTER USER current_user WITH PASSWORD '{USER_PASSWORD}'"
        )
    return name


def expect_sqlstate(conn, statement, code):
    with pytest.raises(psycopg.Error) as exc:
        conn.execute(statement)
    assert exc.value.sqlstate == code, (
        f"{statement}: expected {code}, got {exc.value.sqlstate}: {exc.value}"
    )
    return exc.value


@pytest.fixture(scope="session")
def admin_db(admin, prefix):
    name = f"{prefix}_admin"
    new_database(admin, name)
    conn = connect(database=name)
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def base_data(admin, admin_db, prefix):
    """Create two databases with two schemas and small permanent tables."""
    other = f"{prefix}_other"
    new_database(admin, other)
    for database in (admin_db.info.dbname, other):
        with connect(database=database) as conn:
            conn.execute("CREATE SCHEMA sales")
            conn.execute("CREATE SCHEMA ops")
    with connect(database=admin_db.info.dbname) as conn:
        conn.execute(
            "CREATE TEMP TABLE seed_orders "
            "(order_id INTEGER, customer_id INTEGER, amount DOUBLE, "
            "status VARCHAR, sold_at TIMESTAMP)"
        )
        conn.execute(
            "INSERT INTO seed_orders VALUES "
            "(1, 10, 10.0, 'paid', TIMESTAMP '2026-01-01 10:00:00'), "
            "(2, 11, 20.0, 'paid', TIMESTAMP '2026-01-02 10:00:00'), "
            "(3, 12, 30.0, 'new',  TIMESTAMP '2026-01-03 10:00:00'), "
            "(4, 13, 40.0, 'cancelled', TIMESTAMP '2026-01-04 10:00:00')"
        )
        conn.execute(
            "CREATE TABLE sales.orders AS SELECT * FROM seed_orders"
        )
        conn.execute(
            "CREATE TEMP TABLE seed_tasks "
            "(task_id INTEGER, order_id INTEGER, state VARCHAR)"
        )
        conn.execute(
            "INSERT INTO seed_tasks VALUES (100, 1, 'done'), (101, 2, 'new')"
        )
        conn.execute(
            "CREATE TABLE ops.tasks AS SELECT * FROM seed_tasks"
        )
        conn.execute(
            "CREATE VIEW sales.order_totals AS "
            "SELECT status, sum(amount) AS total "
            "FROM sales.orders GROUP BY status"
        )
    with connect(database=other) as conn:
        conn.execute(
            "CREATE TEMP TABLE seed_other "
            "(order_id INTEGER, source VARCHAR)"
        )
        conn.execute(
            "INSERT INTO seed_other VALUES (1, 'beta'), (2, 'beta')"
        )
        conn.execute(
            "CREATE TABLE sales.orders AS SELECT * FROM seed_other"
        )
    return {"db": admin_db.info.dbname, "other": other}
