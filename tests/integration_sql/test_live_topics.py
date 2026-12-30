"""Live-server regression for the operational feature surface.

These tests deliberately start a real server (source entrypoint by default,
or MDTPDB_TEST_SERVER_EXE to exercise a built artifact) and cover:

- Flight data loading and import;
- startup/environment parameters;
- catalog commands and system functions;
- all supported join families;
- metadata backup.
"""

from __future__ import annotations

import datetime
import os
import shutil
import socket
import threading
import time
import uuid
from decimal import Decimal
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

psycopg = pytest.importorskip("psycopg")

from mdtpdb import __version__
from mdtpdb.protocols.flight.flight_client import MdtpFlightClient

from live_server import ADMIN_PASSWORD, USER_PASSWORD, LiveServer

pytestmark = pytest.mark.integration


@pytest.fixture
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=2)
    try:
        server.start()
        yield server
    finally:
        server.close()


def _new_database(server, admin) -> str:
    name = f"topic_{uuid.uuid4().hex[:10]}"
    admin.execute(f"CREATE DATABASE {name}")
    return name


def test_flight_empty_upload_registers_empty_table(live_server):
    admin = live_server.connect_admin()
    db = _new_database(live_server, admin)
    admin.close()

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database=db,
        )
        empty = pa.table(
            {"id": pa.array([], type=pa.int64())}
        )
        result = client.put(
            empty,
            "empty_upload",
            database=db,
            schema="public",
            mode="append",
        )
        assert result["rows"] == 0
        with live_server.connect(database=db) as conn:
            assert conn.execute(
                "SELECT count(*) FROM public.empty_upload"
            ).fetchone()[0] == 0
    finally:
        client.logout()


def test_flight_request_id_replays_without_duplicate_rows(live_server):
    admin = live_server.connect_admin()
    db = _new_database(live_server, admin)
    admin.close()

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(user="admin", password=ADMIN_PASSWORD, database=db)
        table = pa.table({"id": [1, 2]})
        request_id = "ingest-" + uuid.uuid4().hex[:10]
        first = client.put(
            table,
            "idempotent_upload",
            database=db,
            schema="public",
            mode="append",
            request_id=request_id,
        )
        second = client.put(
            table,
            "idempotent_upload",
            database=db,
            schema="public",
            mode="append",
            request_id=request_id,
        )
        assert first["rows"] == 2
        assert second["rows"] == 2
    finally:
        client.logout()

    with live_server.connect(database=db) as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.idempotent_upload"
        ).fetchone()[0] == 2


def test_ctas_request_id_hint_replays_without_error(live_server):
    admin = live_server.connect_admin()
    db = _new_database(live_server, admin)
    admin.close()
    request_id = "ctas-" + uuid.uuid4().hex[:10]
    sql = (
        f"/* mdtpdb_request_id={request_id} */ "
        "CREATE TABLE public.idempotent_ctas AS SELECT * FROM seed"
    )

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TEMP TABLE seed (id INTEGER)"
        )
        conn.execute("INSERT INTO seed VALUES (1), (2)")
        conn.execute(sql)
        conn.execute(sql)
        assert conn.execute(
            "SELECT count(*) FROM public.idempotent_ctas"
        ).fetchone()[0] == 2


def test_backup_metadata_and_manifest_restore_drill(live_server):
    admin = live_server.connect_admin()
    db = _new_database(live_server, admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.regular AS "
            "SELECT * FROM (VALUES (1), (2)) AS t(id)"
        )
        conn.execute(
            "CREATE TABLE public.partitioned_events "
            "(event_date DATE, id BIGINT) "
            "PARTITION BY RANGE (event_date)"
        )
        conn.execute(
            "ALTER TABLE public.partitioned_events "
            "SET PARTITION INTERVAL '1 month'"
        )

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(user="admin", password=ADMIN_PASSWORD, database=db)
        client.put(
            pa.table(
                {
                    "event_date": [
                        datetime.date(2026, 1, 10),
                        datetime.date(2026, 2, 10),
                    ],
                    "id": [1, 2],
                }
            ),
            "partitioned_events",
            database=db,
            schema="public",
            mode="append",
        )
    finally:
        client.logout()

    backup_dir = live_server.root / "backup-drill"
    backup_dir.mkdir()
    backup_catalog = backup_dir / "catalog.duckdb"
    with live_server.connect(database=db) as conn:
        manifest = conn.execute(
            "SELECT kind, path, file_exists FROM mdp.backup_manifest"
        ).fetchall()
        conn.execute(
            "SELECT * FROM mdp_backup_metadata("
            f"'{backup_catalog.as_posix()}')"
        ).fetchall()
        assert conn.execute(
            "SELECT count(*) FROM public.regular"
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT count(*) FROM public.partitioned_events"
        ).fetchone()[0] == 2

    assert backup_catalog.is_file()
    assert any(
        kind == "managed_file" and "partitions" in path
        for kind, path, exists in manifest
        if exists
    )
    assert all(
        exists for kind, _path, exists in manifest
        if kind in ("catalog", "catalog_wal", "managed_file")
    )

    copied: dict[str, Path] = {}
    for index, (kind, path, exists) in enumerate(manifest):
        if kind != "managed_file" or not exists:
            continue
        target = backup_dir / f"data-{index}.bin"
        shutil.copy2(path, target)
        copied[path] = target

    live_server.stop()
    for path in copied:
        Path(path).unlink(missing_ok=True)
    for name in ("system.db", "system.db.wal", "dml.wal"):
        (live_server.root / name).unlink(missing_ok=True)
    (live_server.root / "data" / "metadata_service.state.json").unlink(
        missing_ok=True,
    )
    shutil.copy2(backup_catalog, live_server.root / "system.db")
    for path, saved in copied.items():
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(saved, path)

    live_server.start()
    with live_server.connect(database=db) as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.regular"
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT count(*) FROM public.partitioned_events"
        ).fetchone()[0] == 2


def test_flight_loading_append_overwrite_and_import(live_server):
    admin = live_server.connect_admin()
    db = _new_database(live_server, admin)
    admin.close()

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database=db,
        )
        first = pa.table({"id": [1, 2], "name": ["a", "b"]})
        appended = client.put(
            first,
            "uploaded",
            database=db,
            schema="public",
            mode="append",
        )
        assert appended["rows"] == 2

        second = pa.table({"id": [3], "name": ["c"]})
        client.put(
            second,
            "uploaded",
            database=db,
            schema="public",
            mode="append",
        )
        with live_server.connect(database=db) as conn:
            assert conn.execute(
                "SELECT count(*) FROM public.uploaded"
            ).fetchone()[0] == 3

        overwritten = client.put(
            pa.table({"id": [9], "name": ["only"]}),
            "uploaded",
            database=db,
            schema="public",
            mode="overwrite",
        )
        assert overwritten["rows"] == 1
        with live_server.connect(database=db) as conn:
            assert conn.execute(
                "SELECT id, name FROM public.uploaded"
            ).fetchall() == [(9, "only")]
    finally:
        client.logout()

    source = live_server.root / "import-source.duckdb"
    source_con = duckdb.connect(str(source))
    try:
        source_con.execute("CREATE TABLE imported AS SELECT 7 AS id")
    finally:
        source_con.close()

    import_db = f"import_{uuid.uuid4().hex[:10]}"
    with live_server.connect() as conn:
        result = conn.execute(
            f"SELECT * FROM mdp_import_duckdb("
            f"'{source.as_posix()}', '{import_db}')"
        ).fetchone()
        assert result is not None
    with live_server.connect(database=import_db) as conn:
        assert conn.execute("SELECT count(*) FROM public.imported").fetchone()[0] == 1


def test_join_matrix_on_real_server(live_server):
    admin = live_server.connect_admin()
    db = _new_database(live_server, admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.jl AS SELECT * FROM "
            "(VALUES (1, 'a'), (2, 'b'), (3, 'c')) AS t(id, val)"
        )
        conn.execute(
            "CREATE TABLE public.jr AS SELECT * FROM "
            "(VALUES (1, 'a'), (2, 'x'), (4, 'z')) AS t(id, val)"
        )

        assert conn.execute(
            "SELECT count(*) FROM jl INNER JOIN jr USING (id)"
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT count(*) FROM jl LEFT JOIN jr USING (id)"
        ).fetchone()[0] == 3
        assert conn.execute(
            "SELECT count(*) FROM jl RIGHT JOIN jr USING (id)"
        ).fetchone()[0] == 3
        assert conn.execute(
            "SELECT count(*) FROM jl FULL OUTER JOIN jr USING (id)"
        ).fetchone()[0] == 4
        assert conn.execute(
            "SELECT count(*) FROM jl CROSS JOIN jr"
        ).fetchone()[0] == 9
        assert conn.execute(
            "SELECT count(*) FROM jl NATURAL JOIN jr"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT count(*) FROM jl SEMI JOIN jr USING (id)"
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT count(*) FROM jl ANTI JOIN jr USING (id)"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT count(*) FROM jl POSITIONAL JOIN jr"
        ).fetchone()[0] == 3
        assert conn.execute(
            "SELECT count(*) FROM jl a ASOF JOIN jr b "
            "ON a.id >= b.id"
        ).fetchone()[0] == 3


def test_catalog_command_matrix(live_server):
    admin = live_server.connect_admin()
    db = _new_database(live_server, admin)
    admin.close()
    with live_server.connect(database=db) as conn:
        conn.execute("CREATE SCHEMA staging")
        conn.execute("CREATE SCHEMA extra")

    folder = live_server.root / "external"
    folder.mkdir()
    pq.write_table(pa.table({"id": [1, 2]}), folder / "part.parquet")

    user = f"cat_{uuid.uuid4().hex[:8]}"
    role = f"catrole_{uuid.uuid4().hex[:8]}"
    with live_server.connect(database=db) as conn:
        conn.execute(
            f"CREATE EXTERNAL TABLE staging.ext STORED AS PARQUET "
            f"LOCATION '{folder.as_posix()}'"
        )
        conn.execute(
            "CREATE VIEW staging.ext_view AS SELECT id FROM staging.ext"
        )
        conn.execute(
            f"CREATE USER {user} WITH PASSWORD '{USER_PASSWORD}'"
        )
        conn.execute(f"CREATE ROLE {role}")
        conn.execute(f"GRANT {role} TO {user}")
        conn.execute(f"GRANT SELECT ON TABLE staging.ext TO {role}")
        conn.execute(
            "SELECT mdp_alter_default_privileges("
            f"'GRANT','TABLES','SELECT','{role}','admin','public')"
        )
        conn.execute("SHOW DATABASES").fetchall()
        conn.execute("SHOW SCHEMAS").fetchall()
        conn.execute("SHOW TABLES").fetchall()
        conn.execute("DROP VIEW staging.ext_view")
        conn.execute(f"REVOKE SELECT ON TABLE staging.ext FROM {role}")
        conn.execute(f"REVOKE {role} FROM {user}")
        conn.execute("DROP TABLE staging.ext")
        conn.execute(f"DROP ROLE {role}")

    with live_server.connect(database=db, user=user, password=USER_PASSWORD) as conn:
        # The user must first change the bootstrap password.
        conn.execute(
            f"ALTER USER current_user WITH PASSWORD '{USER_PASSWORD}'"
        )
        assert conn.execute("SELECT 1").fetchone()[0] == 1


def test_drop_database_schema_and_user(live_server):
    admin = live_server.connect_admin()
    db = f"dropdb_{uuid.uuid4().hex[:8]}"
    db2 = f"dropdb2_{uuid.uuid4().hex[:8]}"
    db_location = live_server.root / "drop_objects" / db
    db2_location = live_server.root / "drop_objects" / db2
    admin.execute(
        f"CREATE DATABASE {db} LOCATION '{db_location.as_posix()}'"
    )
    admin.execute(
        f"CREATE DATABASE {db2} LOCATION '{db2_location.as_posix()}'"
    )
    admin.close()

    external = live_server.root / "drop_external"
    external.mkdir()
    pq.write_table(pa.table({"id": [1]}), external / "part.parquet")

    with live_server.connect(database=db) as conn:
        conn.execute("CREATE SCHEMA staging")
        conn.execute("CREATE TABLE staging.events (id BIGINT)")
        conn.execute("INSERT INTO staging.events VALUES (1) WAIT 10")
        conn.execute(
            "CREATE VIEW staging.events_view AS SELECT id FROM staging.events"
        )
        conn.execute(
            f"CREATE EXTERNAL TABLE staging.external_events "
            f"STORED AS PARQUET LOCATION '{external.as_posix()}'"
        )
        with pytest.raises(psycopg.Error):
            conn.execute("DROP SCHEMA staging")
        conn.execute("DROP SCHEMA staging CASCADE")
        assert not (db_location / "staging").exists()
        assert external.exists()

        conn.execute(
            f"CREATE EXTERNAL TABLE public.ext_to_drop "
            f"STORED AS PARQUET LOCATION '{external.as_posix()}'"
        )
        conn.execute("DROP EXTERNAL TABLE public.ext_to_drop")
        assert external.exists()

    user = f"dropuser_{uuid.uuid4().hex[:8]}"
    with live_server.connect(database=db) as conn:
        conn.execute(
            f"CREATE USER {user} WITH PASSWORD '{USER_PASSWORD}'"
        )
        conn.execute(f"DROP USER {user}")
        with pytest.raises(psycopg.Error):
            conn.execute("DROP USER admin")
        with pytest.raises(psycopg.OperationalError):
            live_server.connect(
                user=user,
                password=USER_PASSWORD,
                database=db,
            )

    with live_server.connect(database="main") as conn:
        with pytest.raises(psycopg.Error):
            conn.execute("DROP DATABASE main")
        conn.execute(f"DROP DATABASE {db2}")
        names = {
            row[0]
            for row in conn.execute("SELECT datname FROM pg_database").fetchall()
        }
        assert db2 not in names
    assert not db2_location.exists()

    admin = live_server.connect_admin()
    try:
        admin.execute(f"DROP DATABASE {db}")
    finally:
        admin.close()
    assert not db_location.exists()


def test_system_functions(live_server):
    admin = live_server.connect_admin()
    admin.close()

    with live_server.connect() as conn:
        assert conn.execute("SELECT mdp_version()").fetchone()[0] == __version__
        assert conn.execute(
            "SELECT mdp_duckdb_version()"
        ).fetchone()[0] == duckdb.__version__
        assert conn.execute("SELECT mdp_current_database()").fetchone()[0] == "main"
        assert conn.execute("SELECT mdp_current_schema()").fetchone()[0] == "public"
        assert conn.execute("SELECT mdp_current_user()").fetchone()[0] == "admin"
        assert conn.execute("SELECT mdp_session_id()").fetchone()[0]
        assert conn.execute("SELECT mdp_uptime_seconds()").fetchone()[0] >= 0
        assert conn.execute("SELECT mdp_catalog_version()").fetchone()[0] >= 1
        assert conn.execute("SELECT mdp_is_superuser()").fetchone()[0] is True
        combined = conn.execute(
            "SELECT mdp_version() AS version, mdp_current_user() AS who"
        ).fetchone()
        assert combined[0]
        assert combined[1] == "admin"
        assert conn.execute("SELECT mdp_query('select 42')").fetchone()[0] == 42
        assert conn.execute("SELECT mdp_refresh_metadata()").fetchone()[0] >= 1


def test_backup_metadata_pg_and_flight(live_server):
    admin = live_server.connect_admin()
    try:
        admin.execute(
            "CREATE TABLE public.backup_source AS SELECT * FROM "
            "(VALUES (1), (2)) AS t(id)"
        )
        backup_path = live_server.root / "backup.duckdb"
        rows = admin.execute(
            f"SELECT * FROM mdp_backup_metadata('{backup_path.as_posix()}')"
        ).fetchall()
        assert rows
        assert backup_path.exists()
    finally:
        admin.close()

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(user="admin", password=ADMIN_PASSWORD)
        flight_path = live_server.root / "backup-flight.duckdb"
        result = client.backup_metadata(str(flight_path))
        assert result
        assert flight_path.exists()
    finally:
        client.logout()

    con = duckdb.connect(str(backup_path))
    try:
        assert con.execute("SELECT count(*) FROM catalog_table").fetchone()[0] >= 1
    finally:
        con.close()


def test_startup_parameters_and_environment(live_server):
    assert live_server.max_sessions == 2
    admin = live_server.connect_admin()
    admin.close()
    client = MdtpFlightClient(live_server.flight_uri)
    try:
        health = client.health()
        assert health["status"] == "ok"
        assert health["resources"]["max_sessions"] == 2
        client.login(user="admin", password=ADMIN_PASSWORD)
    finally:
        client.logout()
    with live_server.connect() as conn:
        assert conn.execute("SELECT mdp_is_superuser()").fetchone()[0] is True


def test_explain_view_keeps_database_context(live_server):
    admin = live_server.connect_admin()
    db = f"explain_{uuid.uuid4().hex[:10]}"
    admin.execute(f"CREATE DATABASE {db}")
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.nation AS "
            "SELECT * FROM (VALUES (1, 'a'), (2, 'b')) AS t(id, name)"
        )
        conn.execute(
            "CREATE VIEW public.v_nation AS SELECT * FROM public.nation"
        )
        for plan_sql in (
            "EXPLAIN SELECT * FROM public.v_nation",
            "EXPLAIN ANALYZE SELECT * FROM public.v_nation",
            "EXPLAIN (FORMAT JSON) SELECT * FROM public.v_nation",
            "EXPLAIN SELECT n.id FROM public.nation n "
            "JOIN public.v_nation v ON n.id = v.id",
            "EXPLAIN WITH x AS (SELECT * FROM public.v_nation) SELECT * FROM x",
        ):
            plan = conn.execute(plan_sql).fetchall()
            assert plan, plan_sql
        assert conn.execute("SELECT count(*) FROM public.v_nation").fetchone()[0] == 2


@pytest.mark.skipif(
    os.environ.get("MDTPDB_TEST_RIFFQ_TYPE_PATCH") != "1",
    reason="requires the patched riffq wheel for time/interval/uint64",
)
def test_type_compat_time_interval_and_ubigint(live_server):
    admin = live_server.connect_admin()
    admin.close()

    def query(expression: str):
        inner = f"SELECT {expression} AS v"
        outer = "SELECT mdp_query('" + inner.replace("'", "''") + "')"
        with live_server.connect() as conn:
            return conn.execute(outer)

    time_cursor = query("TIME '12:34:56.123456'")
    assert time_cursor.description[0].type_code == 1083
    assert time_cursor.fetchone()[0] == datetime.time(12, 34, 56, 123456)

    timetz_cursor = query("TIMETZ '12:34:56.123456+03'")
    # The patched riffq preserves TIMETZ as PostgreSQL OID 1266, including
    # the original UTC offset.
    assert timetz_cursor.description[0].type_code == 1266
    assert timetz_cursor.fetchone()[0] == datetime.time(
        12,
        34,
        56,
        123456,
        tzinfo=datetime.timezone(datetime.timedelta(hours=3)),
    )

    interval_cursor = query(
        "CAST('1 day 02:03:04.123456' AS INTERVAL)"
    )
    assert interval_cursor.description[0].type_code == 1186
    assert interval_cursor.fetchone()[0] == datetime.timedelta(
        days=1, seconds=7384, microseconds=123456
    )

    uint_cursor = query("18446744073709551615::UBIGINT")
    assert uint_cursor.description[0].type_code == 1_900_000_007
    assert uint_cursor.fetchone()[0] == "18446744073709551615"

def test_pg_database_listing_reflects_new_database(live_server):
    admin = live_server.connect_admin()
    db = _new_database(live_server, admin)
    admin.close()

    with live_server.connect(database="main") as conn:
        rows = conn.execute(
            "SELECT datname FROM pg_database "
            "WHERE datallowconn ORDER BY 1"
        ).fetchall()
        assert (db,) in rows
        qualified = conn.execute(
            "SELECT datname FROM pg_catalog.pg_database ORDER BY 1"
        ).fetchall()
        assert (db,) in qualified



def test_plaintext_cancel_request_stops_psycopg_query(live_server):
    admin = live_server.connect_admin()
    conn = live_server.connect()
    outcome = {}
    query = "SELECT count(*) FROM range(20000000000)"

    def run():
        try:
            conn.execute(query).fetchone()
        except Exception as exc:  # noqa: BLE001 - assert on the driver error below
            outcome["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    try:
        worker.start()
        session_id = None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            row = admin.execute(
                "SELECT session_id, host, client_ip FROM mdp.active_queries "
                "WHERE query LIKE 'SELECT count(*) FROM range(20000000000)%' "
                "AND state = 'running'"
            ).fetchone()
            if row:
                session_id, active_host, active_client_ip = row
                break
            if not worker.is_alive():
                break
            time.sleep(0.05)
        assert session_id is not None, "query did not become visible"
        assert active_host == socket.gethostname()
        assert active_client_ip == "127.0.0.1"
        assert worker.is_alive(), "query finished before cancel"

        conn.cancel()
        worker.join(timeout=15)
        assert not worker.is_alive(), "CancelRequest did not stop the query"
        error = outcome.get("error")
        assert error is not None, "cancelled query unexpectedly succeeded"
        assert "57014" in str(error) or "canceling statement" in str(error).lower()

        assert conn.execute("SELECT 1").fetchone()[0] == 1
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            remaining = admin.execute(
                "SELECT count(*) FROM mdp.active_queries "
                f"WHERE session_id = '{session_id}'"
            ).fetchone()[0]
            if remaining == 0:
                break
            time.sleep(0.05)
        assert remaining == 0
    finally:
        conn.close()
        admin.close()


def test_max_sessions_per_user_is_enforced():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=4, max_sessions_per_user=1)
    try:
        server.start()
        first = server.connect_admin()
        second = None
        try:
            assert first.execute("SELECT 1").fetchone()[0] == 1
            second = server.connect_admin()
            with pytest.raises(Exception) as exc_info:
                second.execute("SELECT 1")
            assert exc_info.value.sqlstate == "53300"
            assert "too many sessions for user" in str(exc_info.value)
        finally:
            if second is not None:
                second.close()
            first.close()
    finally:
        server.close()
