"""Live contract tests for the typed MDTP Flight API and system views."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid

import duckdb
import pyarrow as pa
import pytest
from pyarrow import flight

from mdtpdb import __version__
from mdtpdb.protocols.flight.flight_client import MdtpFlightClient
from mdtpdb.protocols.flight_sql import FlightSql_pb2 as fs
from mdtpdb.protocols.flight_sql.protocol import pack_any
from mdtpdb.protocols.mdtp_flight import MdtpFlight_pb2 as api
from mdtpdb.protocols.mdtp_flight.protocol import (
    COMMAND_ACTION,
    pack_message,
    unpack_result,
)

from live_server import ADMIN_PASSWORD, LiveServer

pytestmark = pytest.mark.integration


@pytest.fixture
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=4)
    try:
        server.start()
        admin = server.connect_admin()
        admin.close()
        yield server
    finally:
        server.close()


def _login(server, database: str | None = None):
    client = MdtpFlightClient(server.flight_uri)
    client.login(
        user="admin",
        password=ADMIN_PASSWORD,
        database=database,
    )
    return client


def _read(client, request):
    info = client.client.get_flight_info(
        flight.FlightDescriptor.for_command(pack_message(request))
    )
    return client.client.do_get(info.endpoints[0].ticket).read_all()


def _command(client, request):
    action = flight.Action(COMMAND_ACTION, pack_message(request))
    raw = next(client.client.do_action(action)).body.to_pybytes()
    return unpack_result(raw, api.CommandResult)


def _detail(result, message_type):
    detail = message_type()
    assert result.detail.Unpack(detail)
    return detail


def _flight_sql_descriptor(command):
    return flight.FlightDescriptor.for_command(pack_any(command))


def _flight_sql_table(client, sql: str):
    info = client.client.get_flight_info(
        _flight_sql_descriptor(fs.CommandStatementQuery(query=sql))
    )
    return client.client.do_get(info.endpoints[0].ticket).read_all()


def _flight_sql_metadata_table(client, command):
    info = client.client.get_flight_info(
        _flight_sql_descriptor(command)
    )
    return client.client.do_get(info.endpoints[0].ticket).read_all()


def _flight_sql_update(client, sql: str) -> int:
    writer, reader = client.client.do_put(
        _flight_sql_descriptor(fs.CommandStatementUpdate(query=sql)),
        pa.schema([]),
    )
    writer.done_writing()
    metadata = reader.read()
    writer.close()
    result = fs.DoPutUpdateResult()
    if metadata is not None:
        result.ParseFromString(metadata.to_pybytes())
    return result.record_count


def test_typed_read_commands_and_system_views(live_server):
    client = _login(live_server)
    try:
        info = _read(client, api.GetServerInfoRequest()).to_pylist()[0]
        assert info["product_name"] == "ModiTopDB"
        assert info["server_version"] == __version__
        assert info["duckdb_version"] == duckdb.__version__
        assert info["api_version"] == "v1"
        assert info["api_major"] == 1
        assert info["supported_api_versions"] == ["v1"]
        assert info["wire_protocol"] == "mdtpdb.flight"
        assert info["flight_sql"] is True
        assert info["system_views"] is True
        assert info["transactions_supported"] is False
        assert info["substrait_supported"] is False
        assert "mdtp_flight" in info["capabilities"]
        assert "system_views" in info["capabilities"]

        views = _read(client, api.ListSystemViewsRequest()).to_pydict()
        assert "sessions" in views["name"]
        assert "active_queries" in views["name"]
        assert "dml_queue" in views["name"]
        assert "table_partitions" in views["name"]
        assert "SELECT * FROM mdp.sessions" in views["example_sql"]
        typed_schema = client.client.get_schema(
            flight.FlightDescriptor.for_command(
                pack_message(api.ListSystemViewsRequest())
            )
        )
        assert "name" in typed_schema.schema.names
        assert "example_sql" in typed_schema.schema.names

        compatibility = _read(
            client,
            api.GetCompatibilityInfoRequest(),
        ).to_pydict()
        by_feature = {
            feature: status
            for feature, status in zip(
                compatibility["feature"],
                compatibility["status"],
            )
        }
        assert by_feature["system_views"] == "native"
        assert by_feature["session_resources"] == "native"
        assert by_feature["transaction_control"] == "unsupported"
        assert by_feature["settings"] == "compatibility_only"

        settings = _read(
            client,
            api.GetSettingsRequest(prefix="sessions."),
        ).to_pydict()
        assert settings["name"]
        assert all(
            name.startswith("sessions.")
            for name in settings["name"]
        )
        assert "sessions.max_sessions" in settings["name"]
        assert _flight_sql_table(
            client,
            "SELECT value FROM mdp.settings "
            "WHERE name = 'sessions.max_sessions'",
        ).to_pydict()["value"] == ["4"]
        compatibility_view = _flight_sql_table(
            client,
            "SELECT feature, status FROM mdp.compatibility",
        ).to_pydict()
        assert "system_views" in compatibility_view["feature"]
        assert "unsupported" in compatibility_view["status"]
        server_info_view = _flight_sql_table(
            client,
            "SELECT server_version, duckdb_version, api_version, api_major, "
            "supported_api_versions FROM mdp.server_info",
        ).to_pydict()
        assert server_info_view == {
            "server_version": [__version__],
            "duckdb_version": [duckdb.__version__],
            "api_version": ["v1"],
            "api_major": [1],
            "supported_api_versions": [["v1"]],
        }
        system_views_view = _flight_sql_table(
            client,
            "SELECT name FROM mdp.system_views",
        ).to_pydict()
        assert "users" in system_views_view["name"]
        assert "system_views" in system_views_view["name"]

        # Standard Flight SQL query and GetSchema take the same system-query
        # path as PostgreSQL, without a session worker.
        sessions = _flight_sql_table(
            client,
            "SELECT session_id, user_name FROM mdp.sessions",
        )
        assert sessions.num_rows >= 1
        assert "session_id" in sessions.column_names

        schema = client.client.get_schema(
            _flight_sql_descriptor(
                fs.CommandStatementQuery(
                    query="SELECT * FROM mdp.sessions"
                )
            )
        )
        assert "session_id" in schema.schema.names

        legacy = client.query(
            "SELECT count(*) AS count FROM mdp.sessions"
        )
        assert legacy.to_pydict()["count"][0] >= 1

        assert _flight_sql_table(
            client,
            "SELECT mdp_version() AS version",
        ).to_pydict()["version"] == [__version__]
        assert _flight_sql_table(
            client,
            "SELECT mdp_duckdb_version() AS version",
        ).to_pydict()["version"] == [duckdb.__version__]
        assert _flight_sql_table(
            client,
            "SELECT mdp_current_user() AS who",
        ).to_pydict()["who"] == ["admin"]
        assert _flight_sql_table(
            client,
            "SELECT mdp_version() AS version, mdp_current_user() AS who",
        ).to_pydict() == {
            "version": [__version__],
            "who": ["admin"],
        }
        assert _flight_sql_table(
            client,
            "SELECT mdp_current_database() AS db",
        ).to_pydict()["db"] == ["main"]
        assert _flight_sql_table(
            client,
            "SELECT mdp_current_schema() AS schema",
        ).to_pydict()["schema"] == ["public"]
        assert _flight_sql_table(
            client,
            "SELECT mdp_session_id() AS session_id",
        ).to_pydict()["session_id"] == [client.session_id]
        assert _flight_sql_table(
            client,
            "SELECT pg_backend_pid() AS pid",
        ).to_pydict()["pid"] == [client.session_id]
        assert _flight_sql_table(
            client,
            "SELECT mdp_is_superuser() AS is_superuser",
        ).to_pydict()["is_superuser"] == [True]
        uptime = _flight_sql_table(
            client,
            "SELECT mdp_uptime_seconds() AS uptime",
        ).to_pydict()["uptime"][0]
        assert uptime >= 0
        assert _flight_sql_table(
            client,
            "SELECT mdp_catalog_version() AS version",
        ).to_pydict()["version"][0] >= 0
        assert client.query(
            "SELECT mdp_version() AS version"
        ).to_pydict()["version"] == [__version__]

        info_schema = client.client.get_schema(
            _flight_sql_descriptor(
                fs.CommandStatementQuery(
                    query="SELECT mdp_version() AS version"
                )
            )
        )
        assert info_schema.schema.names == ["version"]
    finally:
        try:
            client.logout()
        except Exception:
            pass


def test_session_resources_get_set_and_sql_update(live_server):
    client = _login(live_server)
    try:
        before = _read(
            client,
            api.GetSessionResourcesRequest(),
        ).to_pylist()[0]
        assert before["memory_limit_bytes"] >= 64 * 1024**2
        assert before["threads"] >= 1

        memory = 128 * 1024**2
        result = _command(
            client,
            api.SetSessionResourcesRequest(
                memory_limit_bytes=memory,
                threads=1,
            ),
        )
        detail = _detail(result, api.SetSessionResourcesResult)
        assert detail.resources.memory_limit_bytes > 0
        assert detail.resources.threads >= 1
        assert detail.resources.requested_memory_bytes == memory
        assert detail.resources.requested_threads == 1

        after = _read(
            client,
            api.GetSessionResourcesRequest(),
        ).to_pylist()[0]
        assert after["requested_memory_bytes"] == memory
        assert after["requested_threads"] == 1

        reset = _command(
            client,
            api.SetSessionResourcesRequest(
                reset_memory=True,
                reset_threads=True,
            ),
        )
        assert reset.affected == 1
        reset_state = _read(
            client,
            api.GetSessionResourcesRequest(),
        ).to_pylist()[0]
        assert reset_state["requested_memory_bytes"] is None
        assert reset_state["requested_threads"] is None

        assert _flight_sql_update(client, "SET mdp_threads = 1") == 0
        sql_state = _read(
            client,
            api.GetSessionResourcesRequest(),
        ).to_pylist()[0]
        assert sql_state["requested_threads"] == 1

        assert _flight_sql_update(client, "SET mdp_memory_limit = '128MB'") == 0
        sql_state = _read(
            client,
            api.GetSessionResourcesRequest(),
        ).to_pylist()[0]
        # parse_size treats the 'MB' suffix as decimal megabytes.
        assert sql_state["requested_memory_bytes"] == 128_000_000

        assert _flight_sql_update(client, "SET mdp_threads = 0") == 0
        assert _flight_sql_update(
            client,
            "SET mdp_memory_limit = 'auto'",
        ) == 0
    finally:
        try:
            client.logout()
        except Exception:
            pass


def test_users_roles_and_default_privileges(live_server):
    client = _login(live_server)
    suffix = uuid.uuid4().hex[:10]
    user_name = f"typed_user_{suffix}"
    role_name = f"typed_role_{suffix}"
    try:
        created = _command(
            client,
            api.CreateUserRequest(
                name=user_name,
                password="TypedUserPass1!",
                superuser=False,
            ),
        )
        assert created.affected == 1

        user = _read(
            client,
            api.GetUserRequest(name=user_name),
        ).to_pylist()[0]
        assert user["name"] == user_name
        assert user["superuser"] is False
        assert user["must_change_password"] is True
        assert user["password_set"] is True

        users = _read(client, api.ListUsersRequest()).to_pydict()
        assert user_name in users["name"]

        changed = _command(
            client,
            api.SetPasswordRequest(
                name=user_name,
                password="TypedUserPass2!",
            ),
        )
        assert changed.affected == 1
        user = _read(
            client,
            api.GetUserRequest(name=user_name),
        ).to_pylist()[0]
        assert user["must_change_password"] is False

        assert _command(
            client,
            api.CreateRoleRequest(name=role_name),
        ).affected == 1
        roles = _read(client, api.ListRolesRequest()).to_pydict()
        assert role_name in roles["role_name"]
        role = _read(
            client,
            api.GetRoleRequest(name=role_name),
        ).to_pylist()[0]
        assert role["role_name"] == role_name
        assert role["member_name"] is None

        assert _command(
            client,
            api.GrantRoleRequest(role=role_name, user=user_name),
        ).affected == 1
        role = _read(
            client,
            api.GetRoleRequest(name=role_name),
        ).to_pylist()[0]
        assert role["member_name"] == user_name

        assert _command(
            client,
            api.RevokeRoleRequest(role=role_name, user=user_name),
        ).affected == 1
        role = _read(
            client,
            api.GetRoleRequest(name=role_name),
        ).to_pylist()[0]
        assert role["member_name"] is None

        assert _command(
            client,
            api.AlterDefaultPrivilegesRequest(
                privileges=["SELECT"],
                object_kind="table",
                grantees=[user_name],
            ),
        ).affected == 1
        defaults = _flight_sql_table(
            client,
            "SELECT grantee, privilege FROM mdp.default_privileges "
            f"WHERE grantee = '{user_name}'",
        )
        assert defaults.to_pydict()["grantee"] == [user_name]
        assert defaults.to_pydict()["privilege"] == ["SELECT"]

        assert _command(
            client,
            api.RevokeRoleRequest(role=role_name, user=user_name),
        ).affected == 0
        assert _command(
            client,
            api.DropRoleRequest(name=role_name),
        ).affected == 1
        assert _command(
            client,
            api.DropUserRequest(name=user_name),
        ).affected == 1
        users = _read(client, api.ListUsersRequest()).to_pydict()
        assert user_name not in users["name"]
    finally:
        try:
            client.logout()
        except Exception:
            pass


def test_admin_commands(live_server):
    admin = live_server.connect_admin()
    try:
        admin.execute(
            "CREATE TABLE public.typed_compact AS "
            "SELECT * FROM (VALUES (1), (2)) AS t(id)"
        )
    finally:
        admin.close()

    client = _login(live_server)
    other = None
    try:
        backup_path = live_server.root / "typed-backup.duckdb"
        backup = _command(
            client,
            api.BackupMetadataRequest(path=str(backup_path)),
        )
        backup_detail = _detail(backup, api.BackupMetadataResult)
        assert backup_detail.snapshot_version >= 0
        assert backup_path.is_file()

        source = live_server.root / "typed-import.duckdb"
        con = duckdb.connect(str(source))
        try:
            con.execute("CREATE TABLE imported AS SELECT 7 AS id")
        finally:
            con.close()
        import_name = f"typed_import_{uuid.uuid4().hex[:8]}"
        imported = _command(
            client,
            api.ImportDuckDBRequest(path=str(source), name=import_name),
        )
        import_detail = _detail(imported, api.ImportDuckDBResult)
        assert import_detail.database == import_name
        assert import_detail.tables == 1
        assert import_detail.rows == 1
        imported_conn = live_server.connect(database=import_name)
        try:
            assert imported_conn.execute(
                "SELECT count(*) FROM public.imported"
            ).fetchone()[0] == 1
        finally:
            imported_conn.close()

        reset = _command(client, api.ResetDmlWalRequest())
        reset_detail = _detail(reset, api.ResetDmlWalResult)
        assert reset_detail.status == "reset"

        other = MdtpFlightClient(live_server.flight_uri)
        other.login(user="admin", password=ADMIN_PASSWORD)
        outcome = {}

        def run_long_query():
            try:
                other.query("SELECT count(*) FROM range(20000000000)")
            except Exception as exc:  # noqa: BLE001 - assert on the driver error
                outcome["error"] = exc

        worker = threading.Thread(target=run_long_query, daemon=True)
        worker.start()
        active = False
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            rows = _flight_sql_table(
                client,
                "SELECT session_id FROM mdp.active_queries "
                f"WHERE session_id = '{other.session_id}'",
            )
            if rows.num_rows:
                active = True
                break
            if not worker.is_alive():
                break
            time.sleep(0.05)
        assert active, "long query did not become active"
        assert worker.is_alive(), "long query finished before cancel"

        cancel = _command(
            client,
            api.CancelQueryRequest(session_id=other.session_id),
        )
        assert cancel.affected == 1
        assert "cancelled" in cancel.message
        worker.join(timeout=15)
        assert not worker.is_alive(), "CancelQuery did not stop the query"
        assert "error" in outcome, "cancelled query unexpectedly succeeded"
        assert other.query("SELECT 1 AS x").to_pydict()["x"] == [1]

        kill = _command(
            client,
            api.KillSessionRequest(session_id=other.session_id),
        )
        assert kill.affected == 1
        remaining = _flight_sql_table(
            client,
            "SELECT count(*) AS count FROM mdp.sessions "
            f"WHERE session_id = '{other.session_id}'",
        )
        assert remaining.to_pydict()["count"] == [0]

        compact = _command(
            client,
            api.CompactRequest(
                database="main",
                schema="public",
                table="typed_compact",
                force=True,
            ),
        )
        assert compact.affected == 1
    finally:
        if other is not None:
            try:
                other.logout()
            except Exception:
                pass
        try:
            client.logout()
        except Exception:
            pass


def test_typed_client_convenience_methods(live_server):
    admin = live_server.connect_admin()
    try:
        admin.execute(
            "CREATE TABLE public.typed_client_compact AS "
            "SELECT * FROM (VALUES (1), (2)) AS t(id)"
        )
    finally:
        admin.close()

    client = _login(live_server)
    suffix = uuid.uuid4().hex[:10]
    user_name = f"typed_client_user_{suffix}"
    role_name = f"typed_client_role_{suffix}"
    other = None
    try:
        info = client.typed.get_server_info()
        assert info["api_version"] == "v1"
        assert info["api_major"] == 1
        views = client.typed.list_system_views()
        assert "sessions" in views.to_pydict()["name"]

        initial = client.typed.get_session_resources()
        assert initial["memory_limit_bytes"] > 0
        updated = client.typed.set_session_resources(threads=1)
        assert updated["requested_threads"] == 1
        assert (
            client.typed.get_session_resources()["requested_threads"] == 1
        )
        reset = client.typed.set_session_resources(
            reset_threads=True,
            reset_memory=True,
        )
        assert reset["requested_threads"] is None

        settings = client.typed.get_settings(prefix="sessions.")
        assert settings.num_rows > 0
        compatibility = client.typed.get_compatibility_info()
        assert "feature" in compatibility.column_names
        assert client.typed.list_users().num_rows >= 0

        assert client.typed.create_user(
            user_name,
            "TypedClientPass1!",
            superuser=False,
        ).affected == 1
        assert client.typed.get_user(user_name)["name"] == user_name
        assert client.typed.set_password(
            user_name,
            "TypedClientPass2!",
        ).affected == 1
        assert client.typed.list_roles().num_rows >= 0
        assert client.typed.create_role(role_name).affected == 1
        assert client.typed.get_role(role_name)["role_name"] == role_name
        assert client.typed.grant_role(
            role_name,
            user_name,
        ).affected == 1
        assert client.typed.revoke_role(
            role_name,
            user_name,
        ).affected == 1
        assert client.typed.alter_default_privileges(
            privileges=["SELECT"],
            object_kind="table",
            grantees=[user_name],
        ).affected == 1
        assert client.typed.drop_role(role_name).affected == 1
        assert client.typed.drop_user(user_name).affected == 1

        backup_path = live_server.root / "typed-client-backup.duckdb"
        backup = client.typed.backup_metadata(str(backup_path))
        assert backup["snapshot_version"] >= 0
        assert backup_path.is_file()

        source = live_server.root / "typed-client-import.duckdb"
        source_con = duckdb.connect(str(source))
        try:
            source_con.execute("CREATE TABLE imported AS SELECT 7 AS id")
        finally:
            source_con.close()
        import_name = f"typed_client_import_{suffix}"
        imported = client.typed.import_duckdb(str(source), import_name)
        assert imported["database"] == import_name
        assert imported["tables"] == 1

        reset_wal = client.typed.reset_dml_wal()
        assert reset_wal["status"] == "reset"

        cancelled = client.typed.cancel_query()
        assert "query" in cancelled.message

        other = MdtpFlightClient(live_server.flight_uri)
        other.login(user="admin", password=ADMIN_PASSWORD)
        killed = client.typed.kill_session(other.session_id)
        assert killed.affected == 1

        compacted = client.typed.compact(
            database="main",
            schema="public",
            table="typed_client_compact",
            force=True,
        )
        assert compacted.affected == 1
    finally:
        if other is not None:
            try:
                other.logout()
            except Exception:
                pass
        try:
            client.logout()
        except Exception:
            pass


def test_flight_sql_metadata_discovers_system_views(live_server):
    client = _login(live_server, database="main")
    try:
        schemas = _flight_sql_metadata_table(
            client,
            fs.CommandGetDbSchemas(
                catalog="main",
                db_schema_filter_pattern="%",
            ),
        ).to_pydict()
        assert "mdp" in schemas["db_schema_name"]

        tables = _flight_sql_metadata_table(
            client,
            fs.CommandGetTables(
                catalog="main",
                db_schema_filter_pattern="mdp",
                table_name_filter_pattern="users",
                include_schema=True,
            ),
        ).to_pydict()
        index = tables["table_name"].index("users")
        assert tables["table_type"][index] == "VIEW"
        schema = pa.ipc.read_schema(
            pa.py_buffer(tables["table_schema"][index])
        )
        assert schema.names == [
            "name",
            "oid",
            "superuser",
            "must_change_password",
            "password_set",
        ]

        assert _flight_sql_table(
            client,
            "SELECT count(*) AS n FROM main.mdp.users",
        ).to_pydict()["n"][0] >= 1
    finally:
        try:
            client.logout()
        except Exception:
            pass


def test_temporary_tables_via_flight_sql_updates(live_server):
    client = _login(live_server)
    suffix = uuid.uuid4().hex[:10]
    table_name = f"f_sql_temp_{suffix}"
    try:
        assert _flight_sql_update(
            client,
            f"CREATE TEMP TABLE {table_name} AS "
            "SELECT * FROM (VALUES (1), (2)) AS t(id)",
        ) == 0
        assert _flight_sql_table(
            client,
            f"SELECT count(*) AS n FROM {table_name}",
        ).to_pydict() == {"n": [2]}

        assert _flight_sql_update(
            client,
            f"INSERT INTO {table_name} VALUES (3)",
        ) == 1
        assert _flight_sql_table(
            client,
            f"SELECT sum(id) AS total FROM {table_name}",
        ).to_pydict() == {"total": [6]}

        assert _flight_sql_update(
            client,
            f"DROP TABLE {table_name}",
        ) == 0

        explicit_name = f"{table_name}_explicit"
        assert _flight_sql_update(
            client,
            f"CREATE TEMP TABLE {explicit_name} (id BIGINT)",
        ) == 0
        assert _flight_sql_update(
            client,
            f"INSERT INTO {explicit_name} VALUES (11)",
        ) == 1
        assert _flight_sql_table(
            client,
            f"SELECT id FROM {explicit_name}",
        ).to_pydict() == {"id": [11]}
        assert _flight_sql_update(
            client,
            f"DROP TABLE IF EXISTS {explicit_name}",
        ) == 0
    finally:
        try:
            client.logout()
        except Exception:
            pass


def test_node_table_file_api(live_server):
    suffix = uuid.uuid4().hex[:10]
    source_name = f"node_src_{suffix}"
    target_name = f"node_dst_{suffix}"
    admin = live_server.connect_admin()
    try:
        admin.execute(
            f"CREATE TABLE public.{source_name} AS "
            "SELECT * FROM (VALUES "
            "(1, 'a'), (2, 'a'), (3, 'b'), (4, NULL)"
            ") AS t(id, category)"
        )
    finally:
        admin.close()

    client = _login(live_server, database="main")
    try:
        files = client.typed.node_list_table_files(
            source_name,
            database="main",
            schema="public",
        ).to_pydict()
        assert files["file"]
        assert files["size_bytes"][0] > 0
        assert files["rows"][0] == 4
        file_name = files["file"][0]

        exported = client.typed.node_export_table_file(
            source_name,
            file_name,
            database="main",
            schema="public",
        )
        assert exported.num_rows == 4
        assert set(exported.column_names) == {"id", "category"}

        stats = client.typed.node_get_table_stats(
            source_name,
            database="main",
            schema="public",
            columns=["category"],
            sample_rows=0,
            top_k=2,
        ).to_pylist()[0]
        assert stats["rows"] == 4
        assert stats["sampled_rows"] == 4
        assert stats["null_count"] == 1
        assert stats["full"] is True
        top = json.loads(stats["top_values"])
        assert top == [
            {"value": "a", "count": 2},
            {"value": "b", "count": 1},
        ]
        file_stats = client.typed.node_get_table_stats(
            source_name,
            database="main",
            schema="public",
            file=file_name,
            columns=["category"],
            sample_rows=0,
        ).to_pylist()[0]
        assert file_stats["rows"] == 4
        assert file_stats["full"] is True

        imported = client.typed.node_import_table_file(
            exported,
            target_name,
            mode="overwrite",
        )
        assert imported["table"] == target_name
        assert imported["rows"] == 4
        assert imported["file"]

        assert _flight_sql_table(
            client,
            f"SELECT count(*) AS n FROM public.{target_name}",
        ).to_pydict() == {"n": [4]}
    finally:
        try:
            client.logout()
        except Exception:
            pass
        admin = live_server.connect_admin()
        try:
            admin.execute(f"DROP TABLE IF EXISTS public.{source_name}")
            admin.execute(f"DROP TABLE IF EXISTS public.{target_name}")
        finally:
            admin.close()


def test_admin_sql_via_flight_sql(live_server):
    admin = live_server.connect_admin()
    try:
        admin.execute(
            "CREATE TABLE public.typed_sql_compact AS "
            "SELECT * FROM (VALUES (1), (2)) AS t(id)"
        )
    finally:
        admin.close()

    client = _login(live_server)
    suffix = uuid.uuid4().hex[:10]
    user_name = f"sql_user_{suffix}"
    role_name = f"sql_role_{suffix}"
    other = None
    try:
        assert _flight_sql_update(
            client,
            f"CREATE USER {user_name} WITH PASSWORD 'SqlUserPass1!'",
        ) == 0
        users = _flight_sql_table(
            client,
            f"SELECT name, superuser FROM mdp.users "
            f"WHERE name = '{user_name}'",
        ).to_pydict()
        assert users == {"name": [user_name], "superuser": [False]}

        assert _flight_sql_update(
            client,
            f"ALTER USER {user_name} WITH PASSWORD 'SqlUserPass2!'",
        ) == 0
        assert _flight_sql_update(
            client,
            f"CREATE ROLE {role_name}",
        ) == 0
        assert _flight_sql_update(
            client,
            f"GRANT {role_name} TO {user_name}",
        ) == 0
        assert _flight_sql_update(
            client,
            f"REVOKE {role_name} FROM {user_name}",
        ) == 0
        assert _flight_sql_update(
            client,
            f"DROP ROLE {role_name}",
        ) == 0
        assert _flight_sql_update(
            client,
            f"DROP USER {user_name}",
        ) == 0

        backup_path = live_server.root / "sql-backup.duckdb"
        backup = _flight_sql_table(
            client,
            f"SELECT * FROM mdp_backup_metadata('{backup_path.as_posix()}')",
        ).to_pylist()[0]
        assert backup["path"] == str(backup_path)
        assert backup_path.is_file()

        source = live_server.root / "sql-import.duckdb"
        source_con = duckdb.connect(str(source))
        try:
            source_con.execute("CREATE TABLE imported AS SELECT 7 AS id")
        finally:
            source_con.close()
        import_name = f"sql_import_{suffix}"
        imported = _flight_sql_table(
            client,
            "SELECT * FROM mdp_import_duckdb("
            f"'{source.as_posix()}', '{import_name}')",
        ).to_pylist()[0]
        assert imported["database"] == import_name
        assert imported["tables"] == 1

        reset = _flight_sql_table(
            client,
            "SELECT * FROM mdp_dml_wal_reset('RESET')",
        ).to_pylist()[0]
        assert reset["status"] == "reset"

        compacted = _flight_sql_table(
            client,
            "SELECT * FROM mdp_compact("
            "'main', 'public', 'typed_sql_compact', true)",
        ).to_pylist()[0]
        assert compacted["database"] == "main"

        other = MdtpFlightClient(live_server.flight_uri)
        other.login(user="admin", password=ADMIN_PASSWORD)
        cancelled = _flight_sql_table(
            client,
            f"SELECT * FROM mdp_cancel('{other.session_id}')",
        ).to_pylist()[0]
        assert cancelled["session_id"] == other.session_id
        killed = _flight_sql_table(
            client,
            f"SELECT * FROM mdp_kill('{other.session_id}')",
        ).to_pylist()[0]
        assert killed["killed"] is True
    finally:
        if other is not None:
            try:
                other.logout()
            except Exception:
                pass
        try:
            client.logout()
        except Exception:
            pass
