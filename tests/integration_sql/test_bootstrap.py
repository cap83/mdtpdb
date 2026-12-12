"""Bootstrap environment variables are initialization-only.

The official PostgreSQL/MySQL images do not reset an existing account when
POSTGRES_PASSWORD / MYSQL_ROOT_PASSWORD is still present in the environment.
MDTPDB follows the same rule; an explicit ALTER USER is required instead.
"""

from __future__ import annotations

import os

import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import INITIAL_PASSWORD, LiveServer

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


def test_restart_does_not_reset_existing_password(live_server):
    changed = "ChangedPass2!"
    with live_server.connect(password="secret124") as conn:
        conn.execute(f"ALTER USER current_user WITH PASSWORD '{changed}'")

    live_server.restart()

    # The environment still contains INITIAL_PASSWORD, but the catalog user
    # already existed, so that value must be ignored.
    with live_server.connect(password=changed) as conn:
        assert conn.execute("SELECT current_user").fetchone() == ("admin",)

    with pytest.raises(psycopg.OperationalError):
        live_server.connect(password=INITIAL_PASSWORD)
